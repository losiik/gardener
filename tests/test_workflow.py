import hmac
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from itertools import count
from pathlib import Path
from threading import Barrier, Event
from time import time
from unittest.mock import Mock, call, patch
from urllib.parse import urlencode

from fastapi.testclient import TestClient
from sqlalchemy import func, select

TEMP = tempfile.TemporaryDirectory()
os.environ.update(
    DATABASE_URL=os.getenv("GARDENER_TEST_DATABASE_URL") or f"sqlite:///{(Path(TEMP.name) / 'test.db').as_posix()}",
    ADMIN_LOGIN="test-admin",
    ADMIN_PASSWORD="test-password",
    SESSION_SECRET="local-workflow-test-not-a-secret-at-least-32-characters",
    SECURE_COOKIES="0",
    TELEGRAM_BOT_TOKEN="",
    TELEGRAM_BOT_USERNAME="GardenerTestBot",
    TELEGRAM_PROXY_URL="",
    TELEGRAM_DISPATCHER_CHAT_ID="-100100",
    TELEGRAM_WEBAPP_URL="",
)

from gardener.api import app
from gardener.bot import apply_update, deliver, delivery_job, read_offset
from gardener.command_menu import command_menu, queue_linked_menus
from gardener.config import settings
from gardener.db import Session, engine, initialize, write_session
from gardener.migrations import DEFAULT_WORK_TYPES
from gardener.models import Draft, House, Outbox, Performer, ReportDraft, Resident, Ticket, WorkType
from gardener.telegram import telegram_client
from gardener.tickets import create_ticket


def tearDownModule():
    engine.dispose()
    TEMP.cleanup()


class Workflow(unittest.TestCase):
    def setUp(self):
        self.client = self.enterContext(TestClient(app))
        self.client.headers["X-Gardener-Request"] = "1"
        self.updates = count(read_offset() or 1)

    def request(self, method, path, body=None, status=200):
        response = self.client.request(method, "/api" + path, json=body)
        self.assertEqual(response.status_code, status, response.text)
        return response.json() if status != 204 else None

    def login(self):
        self.request("POST", "/login", {"username": "test-admin", "password": "test-password"})

    def add(self, section, **body):
        return self.request("POST", "/directory/" + section, body, 201)

    def send(self, user, *, update_id=None, **fields):
        apply_update({"update_id": update_id or next(self.updates),
                      "message": {"from": {"id": user}, "chat": {"type": "private"}, **fields}})

    def press(self, user, data, *, update_id=None):
        apply_update({"update_id": update_id or next(self.updates), "callback_query": {
            "id": "test-callback", "from": {"id": user}, "message": {"chat": {"type": "private"}}, "data": data,
        }})

    def invite(self, section, person):
        return self.request("POST", f"/directory/{section}/{person['id']}/invite")["command"]

    def test_personal_command_menu_follows_linked_roles(self):
        self.login()
        user = 5_000_100_200
        house = self.add("houses", address="Дом для проверки команд")
        resident = self.add("residents", name="Житель и исполнитель", house_id=house["id"])
        performer = self.add("staff", name="Житель и исполнитель")
        self.assertEqual([item["command"] for item in command_menu()], ["start", "help"])

        def delivered_menus():
            stopped = Event()
            telegram = Mock()

            def stop_on_empty():
                job, payload = delivery_job()
                if job is None:
                    stopped.set()
                return job, payload

            with patch("gardener.bot.delivery_job", side_effect=stop_on_empty):
                deliver(telegram, stopped)
            return [[item["command"] for item in call.kwargs["commands"]]
                    for call in telegram.call.call_args_list
                    if call.args == ("setMyCommands",) and call.kwargs["scope"] == {"type": "chat", "chat_id": user}]

        self.send(user, text=self.invite("residents", resident))
        self.assertEqual(delivered_menus(), [["new", "my", "cancel"]])
        self.send(user, text=self.invite("staff", performer))
        self.assertEqual(delivered_menus(), [["new", "my", "cancel", "jobs"]])
        with write_session() as db:
            queue_linked_menus(db)
        self.assertEqual(delivered_menus(), [["new", "my", "cancel", "jobs"]])

        self.request("PATCH", f"/directory/residents/{resident['id']}", {
            "name": resident["name"], "house_id": house["id"], "active": False,
        })
        self.assertEqual(delivered_menus(), [["jobs"]])
        self.request("PATCH", f"/directory/staff/{performer['id']}", {
            "name": performer["name"], "active": False,
        })
        self.assertEqual(delivered_menus(), [["start", "help"]])

    def test_area_report_and_access(self):
        self.request("GET", "/tickets", status=401)
        self.assertEqual(self.client.post("/api/login", headers={"X-Gardener-Request": ""}).status_code, 403)
        self.login()
        home = self.add("houses", address="Тестовая улица, 12")
        author = self.add("residents", name="Алёна Котова", house_id=home["id"])
        types = {item["name"]: item for item in self.request("GET", "/directory/work-types")}
        request_type, unstaffed_type = types["Электрика"], types["Сантехника"]
        person = self.add("staff", name="Павел Специалист", work_type_ids=[request_type["id"]])
        other = self.add("staff", name="Олег Другой", work_type_ids=[])
        vendor = self.add("contractors", name="Внешняя бригада", work_type_ids=[request_type["id"]])
        self.request("PATCH", f"/directory/contractors/{vendor['id']}", {
            "name": vendor["name"], "contact": "Диспетчер подрядчика", "work_type_ids": [request_type["id"]],
        })
        expired = self.invite("residents", author)
        new_invite = self.invite("residents", author)
        self.send(10001, text=expired)
        self.send(10001, text=new_invite)
        self.send(10002, text=new_invite)
        self.send(10101, text=self.invite("staff", person))
        self.send(10102, text=self.invite("staff", other))
        self.send(10002, text="/new")
        self.send(10001, text="/new")
        with Session() as db:
            self.assertIsNone(db.get(Draft, 10002))
            draft = db.get(Draft, 10001)
            self.assertIsNotNone(draft)
            key = "d:" + draft.data["nonce"] + ":"
        self.press(10001, key + "area")
        self.press(10001, key + "urgent")
        self.send(10001, text="У въезда не горят два фонаря")
        with Session() as db:
            prompt = db.scalar(select(Outbox).order_by(Outbox.id.desc()).limit(1))
            self.assertEqual(prompt.payload["reply_markup"]["inline_keyboard"], [[{
                "text": "Поделиться геолокацией", "callback_data": key + "request_location",
            }]])
        self.press(10001, key + "request_location")
        with Session() as db:
            keyboard = db.scalar(select(Outbox).where(Outbox.method == "sendMessage")
                                 .order_by(Outbox.id.desc()).limit(1))
            self.assertEqual(keyboard.payload["reply_markup"]["keyboard"], [[{
                "text": "Поделиться геолокацией", "request_location": True,
            }]])
        self.send(10001, location={"latitude": 55.7, "longitude": 37.3})
        with Session() as db:
            attachments, confirmation = db.scalars(select(Outbox).order_by(Outbox.id.desc()).limit(2)).all()
            self.assertEqual(confirmation.payload["reply_markup"], {"remove_keyboard": True})
            self.assertEqual(attachments.payload["text"], "Хотите прикрепить фото к заявке?")
            self.assertEqual(attachments.payload["reply_markup"]["inline_keyboard"], [
                [{"text": "Прикрепить фото", "callback_data": key + "photos"}],
                [{"text": "Проверить заявку", "callback_data": key + "review"}],
            ])
        self.press(10001, key + "photos")
        with Session() as db:
            prompt = db.scalar(select(Outbox).where(Outbox.method == "sendMessage")
                               .order_by(Outbox.id.desc()).limit(1))
            self.assertEqual(prompt.payload["text"], "Прикрепите до 5 фото.")
            self.assertEqual(prompt.payload["reply_markup"]["inline_keyboard"],
                             [[{"text": "Проверить заявку", "callback_data": key + "review"}]])
        self.send(10001, photo=[{"file_id": "small"}, {"file_id": "large"}])
        with Session() as db:
            progress = db.scalar(select(Outbox).order_by(Outbox.id.desc()).limit(1))
            self.assertEqual(progress.payload["text"], "Прикреплено фото: 1 из 5.")
            self.assertEqual(progress.payload["reply_markup"]["inline_keyboard"],
                             [[{"text": "Проверить заявку", "callback_data": key + "review"}]])
        self.press(10001, key + "review")
        update_id = next(self.updates)
        self.press(10001, key + "submit", update_id=update_id)
        self.press(10001, key + "submit", update_id=update_id)

        result = self.request("GET", "/tickets?q=АЛЁНА&priority=urgent")
        self.assertEqual(result["total"], 1)
        ticket_id = result["items"][0]["id"]
        ticket_path = "/tickets/" + str(ticket_id)
        ticket = self.request("GET", ticket_path)
        self.assertEqual(ticket["work_type_id"], request_type["id"])
        self.assertEqual(ticket["performer_id"], person["id"])
        self.assertEqual((ticket["latitude"], ticket["longitude"], ticket["photo_count"]), (55.7, 37.3, 1))
        with Session() as db:
            outgoing = db.scalars(select(Outbox).where(Outbox.ticket_id == ticket_id)).all()
            self.assertEqual({row.method for row in outgoing}, {"sendMessage", "sendLocation", "sendPhoto"})
            self.assertTrue(all(row.payload["chat_id"] == 10101 for row in outgoing))
            self.assertTrue(any(row.payload.get("chat_id") == "-100100" for row in db.scalars(select(Outbox))))
        self.press(10102, f"job:{ticket_id}:in_progress")
        self.assertEqual(self.request("GET", ticket_path)["status"], "new")
        self.press(10101, f"job:{ticket_id}:in_progress")
        self.assertEqual(self.request("GET", ticket_path)["status"], "in_progress")
        with Session() as db:
            messages = db.scalars(select(Outbox).order_by(Outbox.id.desc()).limit(3)).all()
            self.assertIn({
                "chat_id": 10001,
                "text": f"Заявка №{ticket_id} · Электрика\nСтатус: В работе\nИсполнитель: {person['name']}",
            }, [entry.payload for entry in messages])
        self.request("PATCH", ticket_path + "/assignment", {"performer_id": vendor["id"]})
        self.press(10101, f"job:{ticket_id}:done")
        self.assertEqual(self.request("GET", ticket_path)["status"], "new")
        self.request("PATCH", ticket_path + "/status", {"status": "in_progress"})
        with Session() as db:
            notification = db.scalar(select(Outbox).order_by(Outbox.id.desc()).limit(1))
            self.assertEqual(notification.payload["chat_id"], 10001)
            self.assertIn(f"\nИсполнитель: {vendor['name']}", notification.payload["text"])
        self.request("PATCH", ticket_path + "/status", {"status": "done"})
        final = self.request("GET", ticket_path)
        self.assertEqual(final["status"], "done")
        self.assertEqual(final["performer_kind"], "contractor")
        self.assertGreaterEqual(len(final["history"]), 6)

        self.send(10001, text="/new")
        with Session() as db:
            key = "d:" + db.get(Draft, 10001).data["nonce"] + ":"
        self.press(10001, key + "home")
        self.press(10001, key + "normal")
        self.send(10001, caption="Капает кран и не горит лампа", photo=[{"file_id": "kitchen"}])
        self.press(10001, key + "review")
        with Session() as db:
            draft = db.get(Draft, 10001)
            self.assertEqual(draft.step, "type")
            self.assertIsNone(draft.data["work_type_id"])
        self.press(10001, key + "type_" + str(request_type["id"]))
        self.press(10001, key + "change_type")
        self.press(10001, key + "type_" + str(unstaffed_type["id"]))
        self.press(10001, key + "submit")
        home_ticket = self.request("GET", "/tickets?unassigned=true&house_id=" + str(home["id"]))["items"][0]
        self.assertEqual(home_ticket["location"], home["address"])
        self.assertIsNone(home_ticket["performer_id"])
        self.assertEqual(home_ticket["work_type_id"], unstaffed_type["id"])
        self.assertEqual(home_ticket["photo_count"], 1)

    def test_photo_upload_can_be_skipped_before_or_after_request(self):
        user = 10005
        nonce = "skip-photos"
        with write_session() as db:
            resident = Resident(name="Житель без фото", telegram_id=user, house=House(address="Дом без фото"))
            work_type = WorkType(name="Проверка заявки без фото")
            db.add_all([resident, work_type])
            db.flush()
            resident_id, work_type_id = resident.id, work_type.id
        for request_photos in (False, True):
            with self.subTest(request_photos=request_photos):
                with write_session() as db:
                    db.add(Draft(telegram_id=user, step="attachments", data={
                        "nonce": nonce, "place": "home", "priority": "normal",
                        "description": "Нужно устранить неисправность", "work_type_id": work_type_id,
                    }))
                if request_photos:
                    self.press(user, f"d:{nonce}:photos")
                self.press(user, f"d:{nonce}:review")
                with Session() as db:
                    self.assertEqual(db.get(Draft, user).step, "review")
                self.press(user, f"d:{nonce}:submit")
                with Session() as db:
                    ticket = db.scalar(select(Ticket).where(Ticket.resident_id == resident_id)
                                       .order_by(Ticket.id.desc()).limit(1))
                    self.assertIsNotNone(ticket)
                    self.assertEqual(ticket.photos, [])

    def test_completion_report_reaches_the_requester(self):
        author, worker, outsider = 10201, 10202, 10203
        with write_session() as db:
            house = House(address="Дом с фотоотчётом")
            resident = Resident(name="Автор заявки", house=house, telegram_id=author)
            performer = Performer(name="Исполнитель", kind="staff", telegram_id=worker)
            another = Performer(name="Другой исполнитель", kind="staff", telegram_id=outsider)
            worker_resident = Resident(name="Исполнитель как житель", house=house, telegram_id=worker)
            category = WorkType(name="Работы с фотоотчётом")
            tickets = [Ticket(resident=resident, house=house, place="home", work_type=category,
                              performer=performer, priority="normal", status="in_progress",
                              description="Починить дверь", photos=["original-photo"]) for _ in range(2)]
            db.add_all([*tickets, another, worker_resident, Draft(
                telegram_id=worker, step="attachments", data={"nonce": "resident-draft", "photos": []},
            )])
            db.flush()
            ticket_id, other_id = [ticket.id for ticket in tickets]
        ticket_path = f"/tickets/{ticket_id}"
        self.request("GET", ticket_path + "/report-photos/0", status=401)
        self.login()

        self.press(outsider, f"job:{ticket_id}:done")
        self.press(worker, f"job:{ticket_id}:done")
        with Session() as db:
            self.assertIsNone(db.get(ReportDraft, outsider))
            nonce = db.get(ReportDraft, worker).nonce
        self.assertEqual(self.request("GET", ticket_path)["status"], "in_progress")
        self.press(worker, "d:resident-draft:photos")
        self.send(worker, photo=[{"file_id": "resident-draft-photo"}])
        with Session() as db:
            self.assertEqual(db.get(Draft, worker).data["photos"], ["resident-draft-photo"])
            self.assertEqual(db.get(ReportDraft, worker).photos, [])
        self.press(worker, f"job:{ticket_id}:done")
        for index in range(6):
            self.send(worker, photo=[{"file_id": f"report-{index}"}])
        self.press(outsider, f"report:{nonce}:submit")
        self.press(worker, f"report:{nonce}:skip")
        self.assertEqual(self.request("GET", ticket_path)["status"], "in_progress")

        self.press(worker, f"report:{nonce}:submit")
        self.press(worker, f"report:{nonce}:submit")
        final = self.request("GET", ticket_path)
        self.assertEqual((final["status"], final["photo_count"], final["report_photo_count"]), ("done", 1, 5))
        with Session() as db:
            self.assertIsNone(db.get(ReportDraft, worker))
            photos = db.scalars(select(Outbox).where(Outbox.ticket_id == ticket_id, Outbox.method == "sendPhoto")
                               .order_by(Outbox.id)).all()
            self.assertEqual([photo.payload["photo"] for photo in photos], [f"report-{i}" for i in range(5)])
            self.assertTrue(all(photo.payload["chat_id"] == author for photo in photos))

        proxy = "http://proxy-test.invalid:3128"
        with patch("gardener.api.settings", replace(settings, bot_token="test-token", telegram_proxy_url=proxy)), \
             patch("gardener.api.telegram_client", wraps=telegram_client) as client_factory, \
             patch("gardener.api.Telegram.photo", side_effect=lambda photo_id: photo_id.encode()):
            self.assertEqual(self.client.get("/api" + ticket_path + "/report-photos/0").content, b"report-0")
            self.assertEqual(self.client.get("/api" + ticket_path + "/photos/0").content, b"original-photo")
        self.assertEqual(client_factory.call_args_list, [call(timeout=15, proxy_url=proxy)] * 2)
        self.request("GET", ticket_path + "/report-photos/5", status=404)

        self.press(worker, f"job:{other_id}:done")
        with Session() as db:
            other_nonce = db.get(ReportDraft, worker).nonce
        self.press(worker, f"report:{other_nonce}:cancel")
        self.assertEqual(self.request("GET", f"/tickets/{other_id}")["status"], "in_progress")
        self.press(worker, f"job:{other_id}:done")
        with Session() as db:
            other_nonce = db.get(ReportDraft, worker).nonce
        self.press(worker, f"report:{other_nonce}:skip")
        without_photos = self.request("GET", f"/tickets/{other_id}")
        self.assertEqual((without_photos["status"], without_photos["report_photo_count"]), ("done", 0))

    def test_directory_deletion_preserves_request_history(self):
        self.login()
        types = {item["name"]: item for item in self.request("GET", "/directory/work-types")}
        self.assertTrue(set(DEFAULT_WORK_TYPES).issubset(types))
        work_type_id = types["Благоустройство"]["id"]
        with write_session() as db:
            house = House(address="Адрес удаляемой записи")
            resident = Resident(name="Удаляемый житель", house=house, telegram_id=10300)
            performer = Performer(name="Удаляемый исполнитель", kind="staff", telegram_id=10301,
                                  work_types=[db.get(WorkType, work_type_id)])
            factory = {"resident": resident, "house": house, "place": "home",
                       "work_type_id": work_type_id, "performer": performer,
                       "description": "Уход за общей территорией", "priority": "normal"}
            current = Ticket(status="in_progress", **factory)
            finished = Ticket(status="done", **factory)
            db.add_all([current, finished])
            db.flush()
            home_id, resident_id, worker_id = house.id, resident.id, performer.id
            current_id, finished_id = current.id, finished.id
        address_path = f"/directory/houses/{home_id}"
        self.request("DELETE", address_path, status=409)
        self.request("DELETE", f"/directory/work-types/{work_type_id}", status=204)
        initialize()
        self.assertNotIn(work_type_id, [item["id"] for item in self.request("GET", "/directory/work-types")])
        self.assertEqual(next(item for item in self.request("GET", "/directory/staff")
                              if item["id"] == worker_id)["work_type_ids"], [])
        self.request("DELETE", f"/directory/staff/{worker_id}", status=204)
        self.assertNotIn(worker_id, [item["id"] for item in self.request("GET", "/directory/staff")])
        current = self.request("GET", f"/tickets/{current_id}")
        self.assertIsNone(current["performer_id"])
        self.assertEqual(current["status"], "new")
        self.request("DELETE", f"/directory/residents/{resident_id}", status=204)
        self.request("POST", f"/directory/residents/{resident_id}/invite", status=404)
        self.request("DELETE", address_path, status=204)
        self.assertNotIn(home_id, [item["id"] for item in self.request("GET", "/directory/houses")])
        finished = self.request("GET", f"/tickets/{finished_id}")
        self.assertEqual((finished["status"], finished["work_type"]), ("done", "Благоустройство"))
        self.assertEqual((finished["resident"], finished["performer"], finished["location"]),
                         ("Удаляемый житель", "Удаляемый исполнитель", "Адрес удаляемой записи"))
        contractor = self.add("contractors", name="Удаляемый подрядчик")
        self.request("DELETE", f"/directory/contractors/{contractor['id']}", status=204)
        self.assertNotIn(contractor["id"], [item["id"] for item in self.request("GET", "/directory/contractors")])
        restored = self.add("houses", address="Адрес удаляемой записи")
        self.assertEqual(restored["id"], home_id)

    def test_location_keyboard_closes_on_text_cancel_and_new_draft(self):
        with write_session() as db:
            house = House(address="Дом для проверки геолокации")
            db.add(Resident(name="Тестовый житель", telegram_id=10003, house=house))
        for text, next_step in [("У детской площадки", "attachments"), ("/cancel", None), ("/new", "place")]:
            with self.subTest(text=text):
                with write_session() as db:
                    db.merge(Draft(telegram_id=10003, step="location", data={"nonce": "old"}))
                self.send(10003, text=text)
                with Session() as db:
                    draft = db.get(Draft, 10003)
                    self.assertEqual(draft.step if draft else None, next_step)
                    if next_step == "attachments":
                        self.assertEqual(draft.data["location_note"], text)
                    latest = db.scalars(select(Outbox).order_by(Outbox.id.desc()).limit(2)).all()
                    confirmation = latest[1] if draft else latest[0]
                    self.assertEqual(confirmation.payload["reply_markup"], {"remove_keyboard": True})

    def test_location_webapp_requires_signed_owner_and_active_draft(self):
        config = replace(settings, bot_token="fake-test-token", webapp_origin="https://gardener.example")
        user = 10004
        with write_session() as db:
            house = House(address="Дом для Mini App")
            db.add(Resident(name="Тестовый житель Mini App", telegram_id=user, house=house))
        self.assertIn(b"/telegram/location.js", self.client.get("/telegram/location").content)
        self.assertEqual(self.client.get("/telegram/location.js").status_code, 200)
        with patch("gardener.bot.settings", config), patch("gardener.location_webapp.settings", config):
            self.send(user, text="/new")
            with Session() as db:
                nonce = db.get(Draft, user).data["nonce"]
            self.press(user, f"d:{nonce}:area")
            self.press(user, f"d:{nonce}:normal")
            self.send(user, text="Капает кран")
            with Session() as db:
                prompt = db.scalar(select(Outbox).order_by(Outbox.id.desc()).limit(1))
                self.assertEqual(prompt.payload["reply_markup"]["inline_keyboard"][0][0]["web_app"]["url"],
                                 f"https://gardener.example/telegram/location?draft={nonce}")

            def signed_init_data(user_id, auth_date):
                fields = {"user": json.dumps({"id": user_id}), "auth_date": str(auth_date)}
                check = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
                secret = hmac.digest(b"WebAppData", config.bot_token.encode(), "sha256")
                return urlencode({**fields, "hash": hmac.digest(secret, check.encode(), "sha256").hex()})

            current_time = int(time())
            form = {"init_data": signed_init_data(user, current_time), "draft": nonce,
                    "latitude": 55.7, "longitude": 37.3}
            route = "/telegram/location"
            self.request("POST", route, {**form, "init_data": "hash=forged"}, 401)
            self.request("POST", route, {**form, "init_data": signed_init_data(user, current_time - 601)}, 401)
            self.request("POST", route, {**form, "init_data": signed_init_data(user + 1, current_time)}, 409)
            wrong_nonce = "0" * 10 if nonce != "0" * 10 else "1" * 10
            self.request("POST", route, {**form, "draft": wrong_nonce}, 409)
            self.request("POST", route, form)
            self.request("POST", route, form)
            self.request("POST", route, {**form, "latitude": 60}, 409)
            with Session() as db:
                draft = db.get(Draft, user)
                self.assertEqual(draft.step, "attachments")
                self.assertEqual((draft.data["latitude"], draft.data["longitude"]), (55.7, 37.3))

    def test_concurrent_requests_distribute_load(self):
        with write_session() as db:
            home = House(address="Дом для параллельных заявок")
            category = WorkType(name="Распределение параллельных заявок")
            residents = [Resident(name=f"Житель {index}", house=home) for index in (1, 2)]
            workers = [Performer(name=f"Мастер {index}", kind="staff", telegram_id=11000 + index,
                                 work_types=[category]) for index in (1, 2)]
            db.add_all([*residents, *workers])
            db.flush()
            resident_ids, category_id = [person.id for person in residents], category.id
        go = Barrier(2)

        def submit(resident_id):
            go.wait(timeout=5)
            with write_session() as db:
                create_ticket(db, db.get(Resident, resident_id), {
                    "work_type_id": category_id, "place": "home", "priority": "normal", "description": "Проверка",
                })

        with ThreadPoolExecutor(max_workers=2) as threads:
            tuple(threads.map(submit, resident_ids))
        with Session() as db:
            count = db.scalar(select(func.count(func.distinct(Ticket.performer_id))).where(Ticket.work_type_id == category_id))
            self.assertEqual(count, 2)
