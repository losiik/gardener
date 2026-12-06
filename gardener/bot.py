import logging
import secrets
import threading
from contextlib import ExitStack
from datetime import UTC, timedelta

from sqlalchemy import select

from .classification import classify_work, local_model
from .command_menu import command_menu, queue_chat_menu, queue_linked_menus
from .config import settings
from .db import Session, initialize, utcnow, write_session
from .invitations import connect
from .models import Draft, Outbox, Performer, PollCursor, ReportDraft, Resident, Ticket, WorkType
from .telegram import Telegram, TelegramError, TelegramProxyError, telegram_client
from .tickets import (
    MAX_REPORT_PHOTOS, OPEN, STATUSES, RuleError, change_status, create_ticket,
    queue, tell_performer, ticket_buttons, ticket_place, ticket_text,
)

logger = logging.getLogger(__name__)
TYPE_PAGE = 8
MAX_PHOTOS = 5
REMOVE_KEYBOARD = {"remove_keyboard": True}


def button(label, payload):
    return {"text": label, "callback_data": payload}


def message(db, user, text, rows=None, *, reply_markup=None):
    if rows:
        reply_markup = {"inline_keyboard": rows}
    extras = {"reply_markup": reply_markup} if reply_markup else {}
    queue(db, "sendMessage", chat_id=user, text=text, **extras)


def answer(db, callback, text=None):
    extras = {"text": text, "show_alert": True} if text else {}
    queue(db, "answerCallbackQuery", callback_query_id=callback["id"], **extras)


def draft_button(draft, label, action):
    return button(label, f"d:{draft.data['nonce']}:{action}")


def lookup_account(db, model, user, *, lock=False):
    query = select(model).where(model.telegram_id == user, model.active.is_(True))
    return db.scalar(query.with_for_update() if lock else query)


def set_step(draft, step, **data):
    draft.step = step
    draft.data = {**draft.data, **data}


def show_types(db, draft, page=0):
    types = db.scalars(select(WorkType).where(WorkType.active.is_(True)).order_by(WorkType.name)
                       .limit(TYPE_PAGE + 1).offset(page * TYPE_PAGE)).all()
    rows = [[draft_button(draft, work.name, f"type_{work.id}")] for work in types[:TYPE_PAGE]]
    nav = []
    if page:
        nav.append(draft_button(draft, "← Назад", f"page_{page - 1}"))
    if len(types) > TYPE_PAGE:
        nav.append(draft_button(draft, "Далее →", f"page_{page + 1}"))
    if nav:
        rows.append(nav)
    if draft.data.get("work_type_id") and draft.data.get("description"):
        rows.append([draft_button(draft, "Вернуться к заявке", "keep_type")])
    if not types:
        prompt = "Виды работ пока не настроены. Обратитесь в службу посёлка."
    elif draft.data.get("description") and not draft.data.get("work_type_id"):
        prompt = "Не удалось уверенно определить вид работ. Уточните, что подходит к заявке."
    else:
        prompt = "Выберите вид работ."
    message(db, draft.telegram_id, prompt, rows)


def ask_priority(db, draft, **data):
    set_step(draft, "priority", **data)
    message(db, draft.telegram_id, "Укажите срочность.",
            [[draft_button(draft, "Обычная", "normal"), draft_button(draft, "Срочно", "urgent")]])


def ask_location(db, draft, text="Нажмите «Поделиться геолокацией» или напишите, где это произошло."):
    label = "Поделиться геолокацией"
    if settings.webapp_origin:
        url = f"{settings.webapp_origin}/telegram/location?draft={draft.data['nonce']}"
        action = {"text": label, "web_app": {"url": url}}
    else:
        action = draft_button(draft, label, "request_location")
    message(db, draft.telegram_id, text, [[action]])


def open_location_keyboard(db, user):
    message(db, user, "Подтвердите отправку точки кнопкой на клавиатуре чата.", reply_markup={
        "keyboard": [[{"text": "Поделиться геолокацией", "request_location": True}]],
        "resize_keyboard": True,
        "one_time_keyboard": True,
    })


def attachments(db, draft, *, requested=False):
    count = len(draft.data.get("photos", []))
    rows = [[draft_button(draft, "Проверить заявку", "review")]]
    if requested and count < MAX_PHOTOS:
        text = f"Прикрепите до {MAX_PHOTOS} фото."
    elif count:
        text = f"Прикреплено фото: {count} из {MAX_PHOTOS}."
    else:
        text = "Хотите прикрепить фото к заявке?"
        rows.insert(0, [draft_button(draft, "Прикрепить фото", "photos")])
    message(db, draft.telegram_id, text, rows)


def save_location(db, draft, **place):
    pause_report(db, draft.telegram_id)
    set_step(draft, "attachments", **place)
    message(db, draft.telegram_id, "Место добавлено к заявке.", reply_markup=REMOVE_KEYBOARD)
    attachments(db, draft)


def review(db, draft, resident):
    data = draft.data
    work_type_id = data.get("work_type_id")
    work_type = db.get(WorkType, work_type_id) if work_type_id else None
    if not work_type or not work_type.active:
        set_step(draft, "type", work_type_id=None)
        show_types(db, draft)
        return
    set_step(draft, "review")
    location = resident.house.address if data["place"] == "home" else data.get("location_note", "Общая территория")
    if data.get("latitude") is not None:
        location += " · геолокация приложена"
    priority = "Срочно" if data["priority"] == "urgent" else "Обычная"
    message(db, draft.telegram_id,
            f"Вид работ — {work_type.name}\n{location}\nСрочность: {priority}\nФото: {len(data.get('photos', []))}\n\n"
            f"{data['description']}",
            [[draft_button(draft, "Отправить заявку", "submit")],
             [draft_button(draft, "Изменить вид работ", "change_type")],
             [draft_button(draft, "Добавить фото", "photos"), draft_button(draft, "Отменить", "cancel")]])


def process_draft_action(db, user, action, draft, resident):
    if action == "cancel":
        db.delete(draft)
        message(db, user, "Черновик удалён.")
    elif draft.step == "place" and action in {"home", "area"}:
        ask_priority(db, draft, place=action)
    elif draft.step == "type" and action.startswith("page_") and action[5:].isdecimal():
        show_types(db, draft, int(action[5:]))
    elif draft.step == "type" and action == "keep_type" and draft.data.get("description") and draft.data.get("work_type_id"):
        review(db, draft, resident)
    elif draft.step == "type" and action.startswith("type_") and action[5:].isdecimal():
        work_type = db.get(WorkType, int(action[5:]))
        if not work_type or not work_type.active:
            show_types(db, draft)
            return "Этот вид работ недоступен. Выберите другой."
        if draft.data.get("description"):
            set_step(draft, "review", work_type_id=work_type.id)
            review(db, draft, resident)
        else:
            ask_priority(db, draft, work_type_id=work_type.id)
    elif draft.step == "priority" and action in {"normal", "urgent"}:
        set_step(draft, "description", priority=action)
        message(db, user, "Опишите, что произошло и что нужно исправить.")
    elif draft.step == "location" and action == "request_location":
        open_location_keyboard(db, user)
    elif draft.step in {"attachments", "review"} and action == "photos":
        set_step(draft, "attachments")
        attachments(db, draft, requested=True)
    elif draft.step == "attachments" and action == "review":
        review(db, draft, resident)
    elif draft.step == "review" and action == "change_type":
        set_step(draft, "type")
        show_types(db, draft)
    elif draft.step == "review" and action == "submit":
        try:
            ticket = create_ticket(db, resident, draft.data)
        except RuleError as exc:
            set_step(draft, "type", work_type_id=None)
            show_types(db, draft)
            return str(exc)
        db.delete(draft)
        message(db, user, f"Заявка №{ticket.id} отправлена. Я сообщу, когда её статус изменится.")
    else:
        return "Эта кнопка устарела. Продолжите по последнему сообщению."
    return None


def show_report(db, draft):
    count = len(draft.photos)
    if count:
        text = f"Прикреплено фото: {count} из {MAX_REPORT_PHOTOS}."
        finish = button("Отправить отчёт и завершить", f"report:{draft.nonce}:submit")
    else:
        text = f"Прикрепите до {MAX_REPORT_PHOTOS} фото выполненной работы."
        finish = button("Завершить без фото", f"report:{draft.nonce}:skip")
    message(db, draft.telegram_id, f"Заявка №{draft.ticket_id} · Отчёт о выполнении\n\n{text}",
            [[finish], [button("Отменить отчёт", f"report:{draft.nonce}:cancel")]])


def start_report(db, ticket, user):
    if ticket.status != "in_progress":
        raise RuleError("Завершить можно заявку в работе.")
    draft = db.get(ReportDraft, user)
    if draft and draft.ticket_id != ticket.id:
        raise RuleError(f"Сначала отправьте или отмените отчёт по заявке №{draft.ticket_id}.")
    if draft is None:
        draft = ReportDraft(telegram_id=user, ticket_id=ticket.id, nonce=secrets.token_hex(5), photos=[])
        db.add(draft)
    draft.active = True
    show_report(db, draft)


def pause_report(db, user):
    draft = db.get(ReportDraft, user)
    if draft and draft.active:
        draft.active = False


def receive_report_photo(db, draft, performer, photo):
    ticket = db.get(Ticket, draft.ticket_id, with_for_update=True)
    if not ticket or ticket.performer_id != performer.id or ticket.status != "in_progress":
        return message(db, draft.telegram_id, "Отчёт по этой заявке больше недоступен.")
    if len(draft.photos) < MAX_REPORT_PHOTOS:
        draft.photos = [*draft.photos, photo]
    show_report(db, draft)


def process_report_action(db, user, nonce, action):
    draft = db.get(ReportDraft, user)
    if not draft or draft.nonce != nonce or action not in {"submit", "skip", "cancel"}:
        return "Эта кнопка отчёта устарела."
    performer = lookup_account(db, Performer, user, lock=True)
    if not performer:
        return "Отчёт по этой заявке вам недоступен."
    ticket = db.get(Ticket, draft.ticket_id, with_for_update=True)
    draft = db.get(ReportDraft, user, populate_existing=True)
    if not draft or not ticket or ticket.performer_id != performer.id or ticket.status != "in_progress":
        return "Отчёт по этой заявке вам недоступен."
    if action == "cancel":
        db.delete(draft)
        message(db, user, "Отчёт отменён. Статус заявки: В работе.")
        return None
    if bool(draft.photos) != (action == "submit"):
        return "Продолжите по кнопке в последнем сообщении об отчёте."
    try:
        change_status(db, ticket, "done", performer.name, performer, report_photos=draft.photos)
    except RuleError as exc:
        return str(exc)
    message(db, user, f"Заявка №{ticket.id} · Выполнена")
    return None


def process_callback(db, callback):
    if callback.get("message", {}).get("chat", {}).get("type") != "private":
        return
    user = callback["from"]["id"]
    parts = callback.get("data", "").split(":")
    error = "Эта кнопка устарела."
    if len(parts) == 3 and parts[0] == "d":
        resident = lookup_account(db, Resident, user, lock=True)
        draft = db.get(Draft, user)
        if resident and draft and parts[1] == draft.data.get("nonce"):
            error = process_draft_action(db, user, parts[2], draft, resident)
            if error is None:
                pause_report(db, user)
    if len(parts) == 3 and parts[0] == "report":
        error = process_report_action(db, user, parts[1], parts[2])
    if len(parts) == 3 and parts[0] == "job" and parts[1].isdecimal():
        performer = lookup_account(db, Performer, user, lock=True)
        ticket = db.get(Ticket, int(parts[1]), with_for_update=True)
        if performer and ticket and ticket.performer_id == performer.id:
            try:
                if parts[2] == "view":
                    if ticket.status in OPEN:
                        tell_performer(db, ticket)
                    else:
                        message(db, user, ticket_text(ticket))
                elif parts[2] == "in_progress":
                    change_status(db, ticket, "in_progress", performer.name, performer)
                    markup = ticket_buttons(ticket)
                    message(db, user, f"Заявка №{ticket.id} · {STATUSES[ticket.status]}",
                            markup["inline_keyboard"] if markup else None)
                elif parts[2] == "done":
                    start_report(db, ticket, user)
                else:
                    raise RuleError("Эта кнопка устарела.")
                error = None
            except RuleError as exc:
                error = str(exc)
        else:
            error = "Заявка вам недоступна."
    answer(db, callback, error)


def show_my_tickets(db, user, resident, performer):
    if resident is None and performer is None:
        return message(db, user, "Подключитесь по приглашению администратора.")
    if resident:
        rows = db.scalars(select(Ticket).where(Ticket.resident_id == resident.id)
                          .order_by(Ticket.id.desc()).limit(10)).all()
        lines = [f"№{ticket.id} · {ticket.work_type.name} · {STATUSES[ticket.status]}" for ticket in rows]
        message(db, user, "Ваши последние заявки\n\n" + "\n".join(lines) if lines else "У вас пока нет заявок.")
    if performer:
        rows = db.scalars(select(Ticket).where(Ticket.performer_id == performer.id, Ticket.status.in_(OPEN))
                          .order_by((Ticket.priority == "urgent").desc(), Ticket.id.desc()).limit(10)).all()
        buttons = [[button(f"№{ticket.id} · {ticket.work_type.name}", f"job:{ticket.id}:view")] for ticket in rows]
        message(db, user, "Назначенные заявки" if buttons else "У вас пока нет открытых заявок.", buttons)


def process_message(db, event):
    if event.get("chat", {}).get("type") != "private" or not event.get("from"):
        return
    user = event["from"]["id"]
    text = event.get("text", "").strip()
    parts = text.split(maxsplit=1)
    command = parts[0].split("@")[0] if parts and parts[0].startswith("/") else None
    if command == "/start" and len(parts) == 2:
        try:
            person = connect(db, parts[1], user)
            if isinstance(person, Performer):
                for ticket in db.scalars(select(Ticket).where(Ticket.performer_id == person.id, Ticket.status.in_(OPEN))):
                    tell_performer(db, ticket)
            message(db, user, f"Telegram подключён. Здравствуйте, {person.name}!")
            queue_chat_menu(db, user)
        except RuleError as exc:
            return message(db, user, str(exc))
    resident = lookup_account(db, Resident, user, lock=True)
    performer = lookup_account(db, Performer, user)
    if command in {"/start", "/help"}:
        if not (resident or performer):
            return message(db, user, "Откройте приглашение от администратора посёлка.")
        lines = [f"{item['description']} — /{item['command']}" for item in
                 command_menu(resident=bool(resident), performer=bool(performer))]
        return message(db, user, "\n".join(lines))
    if command in {"/my", "/jobs"}:
        return show_my_tickets(db, user, resident if command == "/my" else None,
                               performer if command == "/jobs" else None)
    if performer and event.get("photo"):
        report_draft = db.get(ReportDraft, user)
        if report_draft and report_draft.active:
            return receive_report_photo(db, report_draft, performer, event["photo"][-1]["file_id"])
    if not resident:
        return message(db, user, "Ваши назначенные заявки — /jobs." if performer else
                       "Чтобы подать заявку, подключитесь по приглашению администратора.")
    draft = db.get(Draft, user)
    if command == "/cancel":
        if draft:
            db.delete(draft)
        markup = REMOVE_KEYBOARD if draft and draft.step == "location" else None
        return message(db, user, "Черновик удалён." if draft else "Открытого черновика нет.", reply_markup=markup)
    if command == "/new":
        pause_report(db, user)
        if not draft:
            draft = Draft(telegram_id=user)
            db.add(draft)
        elif draft.step == "location":
            message(db, user, "Начинаем новую заявку.", reply_markup=REMOVE_KEYBOARD)
        draft.step, draft.data = "place", {"nonce": secrets.token_hex(5)}
        return message(db, user, "Где возникла проблема?",
                       [[draft_button(draft, "В доме", "home"), draft_button(draft, "На общей территории", "area")]])
    if not draft:
        return message(db, user, "Новая заявка — /new. Мои заявки — /my.")
    if draft.step == "description":
        description = text or event.get("caption", "").strip()
        if command or not 1 <= len(description) <= 1500:
            return message(db, user, "Отправьте описание проблемы текстом до 1500 символов.")
        pause_report(db, user)
        photos = [event["photo"][-1]["file_id"]] if event.get("photo") else []
        work_type_id = draft.data.get("work_type_id")
        if not work_type_id:
            categories = db.execute(select(WorkType.id, WorkType.name).where(WorkType.active.is_(True))).all()
            work_type_id = classify_work(description, [(row.id, row.name) for row in categories])
        set_step(draft, "location" if draft.data["place"] == "area" else "attachments",
                 description=description, photos=photos, work_type_id=work_type_id)
        if draft.step == "location":
            return ask_location(db, draft)
        return attachments(db, draft)
    if draft.step == "location":
        if location := event.get("location"):
            return save_location(db, draft, latitude=location["latitude"], longitude=location["longitude"])
        if text and not command and len(text) <= 240:
            return save_location(db, draft, location_note=text)
        return ask_location(db, draft, "Поделитесь геолокацией кнопкой или опишите место текстом до 240 символов.")
    if draft.step in {"attachments", "review"} and event.get("photo"):
        photos = draft.data.get("photos", [])
        if len(photos) >= MAX_PHOTOS:
            return message(db, user, f"Приложено {MAX_PHOTOS} фото. Продолжите по последнему сообщению.")
        set_step(draft, "attachments", photos=[*photos, event["photo"][-1]["file_id"]])
        return attachments(db, draft)
    return message(db, user, "Продолжите по кнопкам в последнем сообщении. Отменить — /cancel.")


def apply_update(update):
    with write_session() as db:
        cursor = db.get(PollCursor, 1, with_for_update=True)
        if update["update_id"] < cursor.next_update:
            return
        if callback := update.get("callback_query"):
            process_callback(db, callback)
        if event := update.get("message"):
            process_message(db, event)
        cursor.next_update = update["update_id"] + 1
        cursor.updated_at = utcnow()


def delivery_job():
    with Session() as db:
        job = db.scalar(select(Outbox).where(Outbox.delivered_at.is_(None), Outbox.failure.is_(None),
                                            Outbox.next_attempt <= utcnow()).order_by(Outbox.id).limit(1))
        if job is None:
            return None, None
        if job.method == "setMyCommands":
            scope = job.payload["scope"]
            user = scope["chat_id"]
            commands = command_menu(resident=bool(lookup_account(db, Resident, user)),
                                    performer=bool(lookup_account(db, Performer, user)))
            return job, {"scope": scope, "commands": commands}
        if job.performer_id is None:
            return job, job.payload
        ticket = db.get(Ticket, job.ticket_id)
        performer = db.get(Performer, job.performer_id)
        valid = (ticket and ticket.performer_id == job.performer_id and ticket.status in OPEN
                 and performer and performer.active and performer.telegram_id == job.payload["chat_id"])
        return job, job.payload if valid else None


def deliver(telegram, stopped):
    while not stopped.is_set():
        try:
            job, payload = delivery_job()
            if job is None:
                stopped.wait(0.4)
                continue
            failure = None
            if payload is not None:
                try:
                    telegram.call(job.method, **payload)
                except TelegramError as exc:
                    failure = exc
            with write_session() as db:
                current = db.get(Outbox, job.id, with_for_update=True)
                current.attempts += 1
                if failure is None:
                    current.delivered_at = utcnow()
                elif failure.code in {400, 401, 403, 404} or current.attempts >= 8:
                    current.failure = str(failure)
                    logger.warning("Telegram notification %s failed: %s", current.id, failure)
                else:
                    delay = failure.retry_after or min(300, 2 ** current.attempts)
                    current.next_attempt = utcnow() + timedelta(seconds=delay)
        except Exception as exc:
            logger.error("Telegram delivery processing failed (%s)", type(exc).__name__)
            stopped.wait(2)


def read_offset():
    with write_session() as db:
        cursor = db.get(PollCursor, 1, with_for_update=True)
        if cursor is None:
            db.add(PollCursor(id=1))
            return 0
        if utcnow() - cursor.updated_at.replace(tzinfo=UTC) >= timedelta(days=6):
            cursor.next_update = 0
            cursor.updated_at = utcnow()
        return cursor.next_update


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if not settings.bot_token:
        raise SystemExit("Укажите TELEGRAM_BOT_TOKEN в .env.")
    local_model()
    initialize()
    stopped = threading.Event()
    with ExitStack() as stack:
        try:
            client = stack.enter_context(telegram_client(timeout=35, proxy_url=settings.telegram_proxy_url))
            delivery_client = stack.enter_context(telegram_client(timeout=12, proxy_url=settings.telegram_proxy_url))
        except TelegramProxyError as exc:
            raise SystemExit(str(exc)) from None
        telegram = Telegram(settings.bot_token, client)
        try:
            identity = telegram.call("getMe")
            if settings.bot_username and identity["username"].lower() != settings.bot_username.lower():
                raise SystemExit("TELEGRAM_BOT_USERNAME отличается от имени бота для заданного токена.")
            telegram.call("setMyCommands", scope={"type": "default"}, commands=command_menu())
        except TelegramError as exc:
            raise SystemExit(str(exc)) from None
        with write_session() as db:
            queue_linked_menus(db)
        worker = threading.Thread(target=deliver, args=(Telegram(settings.bot_token, delivery_client), stopped), daemon=True)
        worker.start()
        logger.info("Telegram bot @%s started", identity["username"])
        try:
            while not stopped.is_set():
                try:
                    updates = telegram.call("getUpdates", offset=read_offset(), timeout=25,
                                            allowed_updates=["message", "callback_query"])
                    for update in updates:
                        apply_update(update)
                except TelegramError as exc:
                    if exc.code in {401, 409}:
                        raise SystemExit(f"{exc}. Проверьте токен, webhook и другие запущенные экземпляры.") from None
                    logger.warning("%s", exc)
                    stopped.wait(exc.retry_after or 3)
                except Exception as exc:
                    logger.error("Telegram update processing failed (%s)", type(exc).__name__)
                    stopped.wait(3)
        except KeyboardInterrupt:
            pass
        finally:
            stopped.set()
            worker.join()


if __name__ == "__main__":
    main()
