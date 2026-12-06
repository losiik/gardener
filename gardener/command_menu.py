from sqlalchemy import select, union

from .models import Performer, Resident
from .tickets import queue

GUEST_COMMANDS = (("start", "Подключиться"), ("help", "Помощь"))
RESIDENT_COMMANDS = (("new", "Подать заявку"), ("my", "Мои заявки"), ("cancel", "Отменить черновик"))
PERFORMER_COMMANDS = (("jobs", "Назначенные заявки"),)


def command_menu(*, resident=False, performer=False):
    commands = (RESIDENT_COMMANDS if resident else ()) + (PERFORMER_COMMANDS if performer else ())
    return [{"command": command, "description": label} for command, label in commands or GUEST_COMMANDS]


def queue_chat_menu(db, user):
    # Determine the current roles when sending, so a late retry cannot restore an outdated menu.
    queue(db, "setMyCommands", scope={"type": "chat", "chat_id": user})


def queue_linked_menus(db):
    users = db.scalars(union(
        select(Resident.telegram_id).where(Resident.telegram_id.is_not(None)),
        select(Performer.telegram_id).where(Performer.telegram_id.is_not(None)),
    ))
    for user in users:
        queue_chat_menu(db, user)
