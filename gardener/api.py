import hmac
import math
import secrets
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.staticfiles import StaticFiles
from itsdangerous import BadSignature, URLSafeTimedSerializer
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from .command_menu import queue_chat_menu
from .config import ROOT, settings
from .db import IS_SQLITE, Session, initialize, utcnow, write_session
from .invitations import invite
from .location_webapp import router as location_router
from .models import Draft, House, Invitation, Outbox, Performer, Resident, Skill, Ticket, WorkType
from .telegram import Telegram, TelegramError, TelegramProxyError, telegram_client
from .tickets import OPEN, RuleError, assign_ticket, change_status, serialize_ticket

COOKIE = "gardener_session"
SESSION_AGE = 8 * 60 * 60
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Status = Literal["new", "in_progress", "done", "cancelled"]
Priority = Literal["normal", "urgent"]
Section = Literal["houses", "residents", "staff", "contractors", "work-types"]
MODELS = {"houses": House, "residents": Resident, "staff": Performer,
          "contractors": Performer, "work-types": WorkType}


@asynccontextmanager
async def lifespan(_):
    initialize()
    yield


app = FastAPI(title="Служба посёлка", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(location_router)


@app.middleware("http")
async def require_same_origin_header(request, call_next):
    if (request.url.path.startswith("/api/") and request.method in {"POST", "PATCH", "DELETE"}
            and request.headers.get("x-gardener-request") != "1"):
        return Response(status_code=403)
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def serializer():
    return URLSafeTimedSerializer(settings.session_secret, salt="gardener-admin-v1")


def admin(request: Request):
    cookie = request.cookies.get(COOKIE)
    if cookie and settings.admin_password and len(settings.session_secret) >= 32:
        try:
            username = serializer().loads(cookie, max_age=SESSION_AGE)
            if username == settings.admin_login:
                return username
        except BadSignature:
            pass
    raise HTTPException(401, "Войдите в админку.")


def checked(db, model, record_id, *, lock=False):
    obj = db.get(model, record_id, with_for_update=lock)
    if obj is None:
        raise HTTPException(404, "Запись не найдена.")
    return obj


def record(db, section, record_id, *, lock=False):
    obj = checked(db, MODELS[section], record_id, lock=lock)
    if obj.deleted_at is not None:
        raise HTTPException(404, "Запись не найдена.")
    if section in {"staff", "contractors"}:
        expected = "staff" if section == "staff" else "contractor"
        if obj.kind != expected:
            raise HTTPException(404, "Запись не найдена.")
    return obj


def encode_record(obj):
    if isinstance(obj, House):
        return {"id": obj.id, "address": obj.address}
    result = {"id": obj.id, "name": obj.name, "active": obj.active}
    if isinstance(obj, Resident):
        result.update(house_id=obj.house_id, address=obj.house.address, telegram=bool(obj.telegram_id))
    if isinstance(obj, Performer):
        result.update(kind=obj.kind, contact=obj.contact, telegram=bool(obj.telegram_id),
                      work_type_ids=[work.id for work in obj.work_types if work.deleted_at is None],
                      work_types=[work.name for work in obj.work_types if work.deleted_at is None])
    return result


class Login(BaseModel):
    username: str = Field(max_length=100)
    password: str = Field(max_length=500)


class DirectoryForm(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name | None = None
    address: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)] | None = None
    active: bool = True
    house_id: int | None = Field(default=None, gt=0)
    contact: Annotated[str, StringConstraints(strip_whitespace=True, max_length=240)] = ""
    work_type_ids: list[int] = Field(default_factory=list, max_length=100)


class Assignment(BaseModel):
    performer_id: int | None = Field(gt=0)


class StatusForm(BaseModel):
    status: Status


def apply_directory(db, section, obj, form):
    if section == "houses":
        if not form.address:
            raise HTTPException(422, "Укажите адрес дома.")
        obj.address = form.address
        return
    if not form.name:
        raise HTTPException(422, "Укажите имя или название.")
    if section == "work-types" and len(form.name) > 100:
        raise HTTPException(422, "Название вида работ должно содержать не более 100 символов.")
    obj.name = form.name
    obj.active = form.active
    if section == "residents":
        if not form.house_id:
            raise HTTPException(422, "Выберите дом.")
        house = checked(db, House, form.house_id, lock=True)
        if house.deleted_at is not None:
            raise HTTPException(422, "Выберите адрес из справочника домов.")
        obj.house = house
    if section in {"staff", "contractors"}:
        obj.kind = "staff" if section == "staff" else "contractor"
        obj.contact = form.contact
        ids = set(form.work_type_ids)
        obj.work_types = db.scalars(select(WorkType).where(
            WorkType.id.in_(ids), WorkType.deleted_at.is_(None),
        ).order_by(WorkType.name)).all()
        if len(obj.work_types) != len(ids):
            raise HTTPException(422, "Один из видов работ не найден.")


@app.get("/api/health")
def health():
    return {"ok": True}


@app.post("/api/login")
def login(form: Login, response: Response):
    if not settings.admin_password or len(settings.session_secret) < 32:
        raise HTTPException(503, "Настройте пароль администратора и секрет сессии.")
    username_ok = secrets.compare_digest(form.username.encode(), settings.admin_login.encode())
    password_ok = hmac.compare_digest(form.password.encode(), settings.admin_password.encode())
    if not (username_ok and password_ok):
        raise HTTPException(401, "Неверный логин или пароль.")
    response.set_cookie(COOKIE, serializer().dumps(settings.admin_login), max_age=SESSION_AGE,
                        httponly=True, secure=settings.secure_cookies, samesite="strict")
    return {"username": settings.admin_login}


@app.post("/api/logout")
def logout(response: Response):
    response.delete_cookie(COOKIE, secure=settings.secure_cookies, httponly=True, samesite="strict")
    return {"ok": True}


@app.get("/api/me")
def me(username: str = Depends(admin)):
    return {"username": username}


@app.get("/api/tickets", dependencies=[Depends(admin)])
def tickets(status: Status | None = None, priority: Priority | None = None, house_id: int | None = None,
            performer_id: int | None = None, work_type_id: int | None = None, unassigned: bool = False,
            q: str = Query("", max_length=160), page: int = Query(1, ge=1),):
    with Session() as db:
        query = select(Ticket).join(Ticket.resident).join(Ticket.work_type).outerjoin(Ticket.house)
        filters_by_field = {
            "status": status, "priority": priority, "house_id": house_id,
            "performer_id": performer_id, "work_type_id": work_type_id,
        }
        for field, value in filters_by_field.items():
            if value is not None:
                query = query.where(getattr(Ticket, field) == value)
        if unassigned:
            query = query.where(Ticket.performer_id.is_(None), Ticket.status == "new")
        if search := q.strip():
            columns = (Ticket.description, Resident.name, WorkType.name, House.address, Ticket.location_note)
            if IS_SQLITE:
                filters = [func.instr(func.unicode_casefold(column), search.casefold()) > 0 for column in columns]
            else:
                filters = [column.icontains(search, autoescape=True) for column in columns]
            number = search.removeprefix("№").removeprefix("#")
            if number.isascii() and number.isdecimal() and len(number) < 10:
                filters.append(Ticket.id == int(number))
            query = query.where(or_(*filters))
        total = db.scalar(select(func.count()).select_from(query.subquery()))
        pages = max(1, math.ceil(total / 25))
        page = min(page, pages)
        rows = db.scalars(query.options(joinedload(Ticket.resident), joinedload(Ticket.house),
                                       joinedload(Ticket.work_type), joinedload(Ticket.performer))
                          .order_by(Ticket.created_at.desc(), Ticket.id.desc())
                          .offset((page - 1) * 25).limit(25)).all()
        counts = dict(db.execute(select(Ticket.status, func.count()).group_by(Ticket.status)).all())
        counts["all"] = sum(counts.values())
        counts["unassigned"] = db.scalar(select(func.count()).select_from(Ticket).where(
            Ticket.performer_id.is_(None), Ticket.status == "new"))
        return {"items": [serialize_ticket(ticket) for ticket in rows], "total": total,
                "counts": counts, "page": page, "pages": pages}


@app.get("/api/tickets/{ticket_id}", dependencies=[Depends(admin)])
def ticket_detail(ticket_id: int):
    with Session() as db:
        ticket = checked(db, Ticket, ticket_id)
        result = serialize_ticket(ticket, detail=True)
        result["delivery_failed"] = bool(db.scalar(select(Outbox.id).where(
            Outbox.ticket_id == ticket.id, Outbox.performer_id == ticket.performer_id,
            Outbox.failure.is_not(None), Outbox.delivered_at.is_(None),
        ).limit(1)))
        return result


@app.patch("/api/tickets/{ticket_id}/assignment")
def assignment(ticket_id: int, form: Assignment, username: str = Depends(admin)):
    try:
        with write_session() as db:
            person = checked(db, Performer, form.performer_id, lock=True) if form.performer_id else None
            ticket = checked(db, Ticket, ticket_id, lock=True)
            assign_ticket(db, ticket, person, username)
            db.flush()
            return serialize_ticket(ticket, detail=True)
    except RuleError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.patch("/api/tickets/{ticket_id}/status")
def status_change(ticket_id: int, form: StatusForm, username: str = Depends(admin)):
    try:
        with write_session() as db:
            ticket = checked(db, Ticket, ticket_id, lock=True)
            change_status(db, ticket, form.status, username)
            db.flush()
            return serialize_ticket(ticket, detail=True)
    except RuleError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.get("/api/tickets/{ticket_id}/photos/{index}", dependencies=[Depends(admin)])
def photo(ticket_id: int, index: int):
    return ticket_photo(ticket_id, index)


@app.get("/api/tickets/{ticket_id}/report-photos/{index}", dependencies=[Depends(admin)])
def report_photo(ticket_id: int, index: int):
    return ticket_photo(ticket_id, index, report=True)


def ticket_photo(ticket_id: int, index: int, *, report=False):
    with Session() as db:
        ticket = checked(db, Ticket, ticket_id)
        if report:
            photos = ticket.completion_report.photos if ticket.completion_report else []
        else:
            photos = ticket.photos
        if index < 0 or index >= len(photos):
            raise HTTPException(404, "Фото не найдено.")
        file_id = photos[index]
    if not settings.bot_token:
        raise HTTPException(503, "Telegram-бот не подключён.")
    try:
        with telegram_client(timeout=15, proxy_url=settings.telegram_proxy_url) as client:
            content = Telegram(settings.bot_token, client).photo(file_id)
    except TelegramProxyError as exc:
        raise HTTPException(503, str(exc)) from None
    except TelegramError as exc:
        raise HTTPException(502, "Фото недоступно в Telegram.") from exc
    return Response(content, media_type="image/jpeg")


@app.get("/api/directory/{section}", dependencies=[Depends(admin)])
def directory(section: Section):
    model = MODELS[section]
    query = select(model).where(model.deleted_at.is_(None)).order_by(
        House.address if model is House else model.name, model.id)
    if model is Performer:
        query = query.where(Performer.kind == ("staff" if section == "staff" else "contractor"))
    with Session() as db:
        return [encode_record(obj) for obj in db.scalars(query)]


@app.post("/api/directory/{section}", status_code=201, dependencies=[Depends(admin)])
@app.patch("/api/directory/{section}/{record_id:int}", dependencies=[Depends(admin)])
def save_directory(section: Section, form: DirectoryForm, request: Request):
    try:
        with write_session() as db:
            record_id = request.path_params.get("record_id")
            model = MODELS[section]
            if record_id:
                obj = record(db, section, record_id, lock=True)
            elif model in {House, WorkType}:
                unique_field = House.address if model is House else WorkType.name
                value = form.address if model is House else form.name
                obj = db.scalar(select(model).where(unique_field == value, model.deleted_at.is_not(None))
                                .with_for_update()) or model()
                obj.deleted_at = None
            else:
                obj = model()
            update_menu = (isinstance(obj, (Resident, Performer)) and obj.telegram_id is not None
                           and obj.active != form.active)
            apply_directory(db, section, obj, form)
            db.add(obj)
            db.flush()
            if update_menu:
                queue_chat_menu(db, obj.telegram_id)
            return encode_record(obj)
    except IntegrityError as exc:
        raise HTTPException(409, "Запись с таким названием уже есть.") from exc


@app.delete("/api/directory/{section}/{record_id:int}", status_code=204)
def delete_directory(section: Section, record_id: int, username: str = Depends(admin)):
    with write_session() as db:
        obj = record(db, section, record_id, lock=True)
        if isinstance(obj, House):
            resident = db.scalar(select(Resident.id).where(
                Resident.house_id == obj.id, Resident.deleted_at.is_(None),
            ).limit(1))
            if resident is not None:
                raise HTTPException(409, "Сначала перенесите жителей на другой адрес или удалите их записи.")
        elif isinstance(obj, WorkType):
            obj.active = False
            db.execute(delete(Skill).where(Skill.work_type_id == obj.id))
        else:
            user = obj.telegram_id
            obj.active = False
            obj.telegram_id = None
            if isinstance(obj, Resident):
                db.execute(delete(Invitation).where(Invitation.resident_id == obj.id, Invitation.used_at.is_(None)))
                if user is not None:
                    db.execute(delete(Draft).where(Draft.telegram_id == user))
            else:
                db.execute(delete(Invitation).where(Invitation.performer_id == obj.id, Invitation.used_at.is_(None)))
                obj.work_types = []
                tickets = db.scalars(select(Ticket).where(Ticket.performer_id == obj.id, Ticket.status.in_(OPEN))
                                     .order_by(Ticket.id).with_for_update()).all()
                for ticket in tickets:
                    assign_ticket(db, ticket, None, username)
            if user is not None:
                queue_chat_menu(db, user)
        obj.deleted_at = utcnow()
    return Response(status_code=204)


@app.post("/api/directory/{section}/{record_id}/invite", dependencies=[Depends(admin)])
def create_invite(section: Section, record_id: int):
    if section not in {"residents", "staff"}:
        raise HTTPException(404, "Для этой записи нет приглашений в Telegram.")
    try:
        with write_session() as db:
            token = invite(db, record(db, section, record_id, lock=True))
    except RuleError as exc:
        raise HTTPException(409, str(exc)) from exc
    link = f"https://t.me/{settings.bot_username}?start={token}" if settings.bot_username else None
    return {"link": link, "command": f"/start {token}", "expires_in_hours": 48}


dist = ROOT / "frontend" / "dist"
if (dist / "index.html").exists():
    app.mount("/", StaticFiles(directory=dist, html=True), name="frontend")
