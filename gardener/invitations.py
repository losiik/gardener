import hashlib
import secrets
from datetime import UTC, timedelta

from sqlalchemy import delete, select

from .db import utcnow
from .models import Invitation, Performer, Resident
from .tickets import RuleError


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def invite(db, person):
    if not person.active:
        raise RuleError("Сначала включите пользователя.")
    if person.telegram_id is not None:
        raise RuleError("Telegram уже подключён.")
    owner = {"resident_id" if isinstance(person, Resident) else "performer_id": person.id}
    db.execute(delete(Invitation).filter_by(**owner).where(Invitation.used_at.is_(None)))
    token = secrets.token_urlsafe(24)
    db.add(Invitation(digest=digest(token), expires_at=utcnow() + timedelta(hours=48), **owner))
    return token


def connect(db, token, telegram_id):
    entry = db.get(Invitation, digest(token))
    if entry is None:
        raise RuleError("Приглашение недействительно. Попросите администратора выдать новое.")
    model, person_id = (Resident, entry.resident_id) if entry.resident_id else (Performer, entry.performer_id)
    person = db.get(model, person_id, with_for_update=True, populate_existing=True)
    entry = db.get(Invitation, digest(token), with_for_update=True, populate_existing=True)
    if not entry or entry.used_at or entry.expires_at.replace(tzinfo=UTC) <= utcnow():
        raise RuleError("Приглашение недействительно. Попросите администратора выдать новое.")
    if not person or not person.active or person.telegram_id is not None:
        raise RuleError("Приглашение больше недоступно.")
    existing = db.scalar(select(model).where(model.telegram_id == telegram_id))
    if existing:
        raise RuleError("Этот Telegram уже связан с другой учётной записью.")
    person.telegram_id = telegram_id
    entry.used_at = utcnow()
    return person
