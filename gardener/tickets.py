from sqlalchemy import case, delete, func, select
from sqlalchemy.orm import Session

from .config import settings
from .db import iso, utcnow
from .models import CompletionReport, Outbox, Performer, ReportDraft, Resident, Skill, Ticket, TicketEvent, WorkType

STATUSES = {"new": "Новая", "in_progress": "В работе", "done": "Выполнена", "cancelled": "Отменена"}
OPEN = ("new", "in_progress")
TRANSITIONS = {"new": {"in_progress", "cancelled"}, "in_progress": {"done", "cancelled"}}
MAX_REPORT_PHOTOS = 5


class RuleError(ValueError):
    pass


def queue(db, method, *, ticket=None, performer=None, **payload):
    db.add(Outbox(method=method, payload=payload, ticket_id=ticket.id if ticket else None,
                  performer_id=performer.id if performer else None))


def log(db, ticket, actor, text):
    ticket.updated_at = utcnow()
    db.add(TicketEvent(ticket_id=ticket.id, actor=actor, text=text))


def target_for(db: Session, work_type_id: int):
    candidates = db.scalars(
        select(Performer).join(Skill).where(
            Skill.work_type_id == work_type_id, Performer.active.is_(True),
            Performer.kind == "staff", Performer.telegram_id.is_not(None),
        ).order_by(Performer.id).with_for_update(of=Performer)
    ).all()
    if not candidates:
        return None
    workload = {
        performer_id: (open_count, last_id)
        for performer_id, open_count, last_id in db.execute(
            select(Ticket.performer_id, func.sum(case((Ticket.status.in_(OPEN), 1), else_=0)),
                   func.max(Ticket.id))
            .where(Ticket.performer_id.in_([person.id for person in candidates]))
            .group_by(Ticket.performer_id)
        )
    }
    return min(candidates, key=lambda person: (*workload.get(person.id, (0, 0)), person.id))


def ticket_place(ticket):
    if ticket.house:
        return ticket.house.address
    return ticket.location_note or "Общая территория"


def ticket_text(ticket):
    priority = "🔴 СРОЧНО" if ticket.priority == "urgent" else "Обычная срочность"
    return (
        f"{priority} · Заявка №{ticket.id}\n"
        f"{ticket.work_type.name} · {ticket_place(ticket)}\n"
        f"Статус: {STATUSES[ticket.status]}\n\n{ticket.description}"
    )


def ticket_buttons(ticket):
    actions = {"new": ("Взять в работу", "in_progress"), "in_progress": ("Завершить", "done")}
    if ticket.status in actions:
        label, status = actions[ticket.status]
        return {"inline_keyboard": [[{"text": label, "callback_data": f"job:{ticket.id}:{status}"}]]}
    return None


def tell_performer(db, ticket):
    person = ticket.performer
    if person is None or not person.active or not person.telegram_id or ticket.status not in OPEN:
        return
    target = {"ticket": ticket, "performer": person, "chat_id": person.telegram_id}
    queue(db, "sendMessage", **target, text=ticket_text(ticket), reply_markup=ticket_buttons(ticket))
    if ticket.latitude is not None and ticket.longitude is not None:
        queue(db, "sendLocation", **target, latitude=ticket.latitude, longitude=ticket.longitude)
    for photo in ticket.photos:
        queue(db, "sendPhoto", **target, photo=photo, caption=f"Заявка №{ticket.id}")


def tell_dispatcher(db, ticket):
    if settings.dispatcher_chat and (ticket.priority == "urgent" or ticket.performer is None):
        assignee = ticket.performer.name if ticket.performer else "требуется назначение"
        queue(db, "sendMessage", chat_id=settings.dispatcher_chat,
              text=f"{ticket_text(ticket)}\n\nИсполнитель: {assignee}")


def create_ticket(db, resident: Resident, data: dict):
    work_type = db.get(WorkType, data["work_type_id"], with_for_update=True, populate_existing=True)
    if not work_type or not work_type.active:
        raise RuleError("Этот вид работ недоступен. Выберите другой.")
    performer = target_for(db, work_type.id)
    place = data["place"]
    ticket = Ticket(
        resident=resident, house=resident.house if place == "home" else None,
        work_type=work_type, performer=performer, place=place,
        location_note=data.get("location_note", ""),
        latitude=data.get("latitude"), longitude=data.get("longitude"),
        description=data["description"], photos=data.get("photos", []), priority=data["priority"],
    )
    db.add(ticket)
    db.flush()
    log(db, ticket, resident.name, "Заявка подана")
    if performer:
        log(db, ticket, "Система", f"Автоматически назначен исполнитель: {performer.name}")
    else:
        log(db, ticket, "Система", "Подходящий исполнитель недоступен")
    tell_performer(db, ticket)
    tell_dispatcher(db, ticket)
    return ticket


def change_status(db, ticket, next_status, actor, performer=None, *, report_photos=()):
    if performer is not None and (not performer.active or ticket.performer_id != performer.id):
        raise RuleError("Заявка назначена другому исполнителю.")
    if next_status not in TRANSITIONS.get(ticket.status, set()):
        raise RuleError("Статус уже изменился или переход недоступен.")
    if next_status == "in_progress" and not ticket.performer_id:
        raise RuleError("Сначала назначьте исполнителя.")
    if report_photos:
        if next_status != "done" or not performer or len(report_photos) > MAX_REPORT_PHOTOS:
            raise RuleError("Фотоотчёт можно отправить при завершении заявки, до пяти фотографий.")
        ticket.completion_report = CompletionReport(photos=list(report_photos))
    if next_status in {"done", "cancelled"}:
        db.execute(delete(ReportDraft).where(ReportDraft.ticket_id == ticket.id))
    ticket.status = next_status
    log(db, ticket, actor, f"Статус изменён на «{STATUSES[next_status]}»")
    if report_photos:
        log(db, ticket, actor, f"Приложен фотоотчёт, фото: {len(report_photos)}")
    if ticket.resident.active and ticket.resident.telegram_id:
        text = f"Заявка №{ticket.id} · {ticket.work_type.name}\nСтатус: {STATUSES[next_status]}"
        if next_status == "in_progress":
            text += f"\nИсполнитель: {ticket.performer.name}"
        queue(db, "sendMessage", chat_id=ticket.resident.telegram_id, text=text)
        for photo in report_photos:
            queue(db, "sendPhoto", ticket=ticket, chat_id=ticket.resident.telegram_id, photo=photo,
                  caption=f"Фотоотчёт по заявке №{ticket.id} · {ticket.work_type.name}")


def assign_ticket(db, ticket, performer, actor):
    if ticket.status not in OPEN:
        raise RuleError("Заявка закрыта.")
    if performer and not performer.active:
        raise RuleError("Исполнитель отключён.")
    if ticket.performer_id == (performer.id if performer else None):
        return
    previous = ticket.performer
    db.execute(delete(ReportDraft).where(ReportDraft.ticket_id == ticket.id))
    ticket.performer = performer
    if ticket.status == "in_progress":
        change_status_to_new(db, ticket, actor)
    text = f"Назначен исполнитель: {performer.name}" if performer else "Назначение снято"
    log(db, ticket, actor, text)
    tell_performer(db, ticket)
    if previous and previous.active and previous.telegram_id:
        queue(db, "sendMessage", chat_id=previous.telegram_id,
              text=f"Заявка №{ticket.id} больше за вами не закреплена.")


def change_status_to_new(db, ticket, actor):
    ticket.status = "new"
    log(db, ticket, actor, "Заявка возвращена в статус «Новая» при смене исполнителя")
    if ticket.resident.active and ticket.resident.telegram_id:
        queue(db, "sendMessage", chat_id=ticket.resident.telegram_id,
              text=f"По заявке №{ticket.id} меняется исполнитель. Статус: Новая")


def serialize_ticket(ticket, *, detail=False):
    result = {
        "id": ticket.id, "description": ticket.description, "work_type_id": ticket.work_type_id,
        "work_type": ticket.work_type.name, "resident": ticket.resident.name, "house_id": ticket.house_id,
        "place": ticket.place, "location": ticket_place(ticket), "priority": ticket.priority,
        "status": ticket.status, "performer_id": ticket.performer_id,
        "performer": ticket.performer.name if ticket.performer else None,
        "performer_kind": ticket.performer.kind if ticket.performer else None,
        "created_at": iso(ticket.created_at), "updated_at": iso(ticket.updated_at),
        "photo_count": len(ticket.photos), "has_location": ticket.latitude is not None,
    }
    if detail:
        result.update(latitude=ticket.latitude, longitude=ticket.longitude,
                      report_photo_count=len(ticket.completion_report.photos) if ticket.completion_report else 0,
                      history=[{"actor": event.actor, "text": event.text, "at": iso(event.at)}
                               for event in ticket.history])
    return result
