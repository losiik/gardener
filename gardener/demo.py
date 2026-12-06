from datetime import timedelta

from sqlalchemy import select

from .config import ROOT
from .db import engine, initialize, utcnow, write_session
from .models import House, Performer, Resident, Ticket, TicketEvent, WorkType
from .tickets import STATUSES


def main():
    expected = (ROOT / "gardener-demo.db").as_posix()
    if engine.url.get_backend_name() != "sqlite" or engine.url.database != expected:
        raise SystemExit("Демонстрационные данные создаются командой run-demo.ps1 в отдельной базе.")
    initialize()
    with write_session() as db:
        if db.scalar(select(House.id).limit(1)):
            return
        houses = [House(address=address) for address in [
            "Лесная улица, 12", "Садовый проезд, 6", "Берёзовая улица, 9", "Речная улица, 21",
        ]]
        people = [Resident(name=name, house=house) for name, house in zip(
            ["Анна Лебедева", "Михаил Воронов", "Елена Морозова", "Алексей Крылов"], houses, strict=True
        )]
        people[0].telegram_id = 900001
        work_types = {work_type.name.casefold(): work_type for work_type in db.scalars(select(WorkType))}
        water, electric, outside, repairs = [work_types.get(name.casefold()) or WorkType(name=name) for name in [
            "Сантехника", "Электрика", "Благоустройство", "Ремонт",
        ]]
        plumber = Performer(name="Павел Смирнов", kind="staff", work_types=[water], telegram_id=900101)
        electrician = Performer(name="Дмитрий Орлов", kind="staff", work_types=[electric], telegram_id=900102)
        groundskeeper = Performer(name="Сергей Волков", kind="staff", work_types=[outside, repairs], telegram_id=900103)
        contractor = Performer(name="Сервисная бригада", kind="contractor", work_types=[repairs])
        db.add_all([*houses, *people, water, electric, outside, repairs, plumber, electrician, groundskeeper, contractor])
        examples = [
            ("Протекает труба в техническом помещении", people[0], water, plumber, "urgent", "new", ""),
            ("Погасли два фонаря у въезда", people[1], electric, electrician, "urgent", "in_progress", "Въезд в посёлок"),
            ("Расшаталась ступенька на крыльце", people[2], repairs, None, "normal", "new", ""),
            ("Нужно убрать ветки с дорожки", people[3], outside, groundskeeper, "normal", "new", "Дорожка у пруда"),
            ("Проверить давление воды", people[3], water, plumber, "normal", "in_progress", ""),
            ("Починить секцию ограждения у площадки", people[0], repairs, contractor, "normal", "in_progress", "Детская площадка"),
            ("Заменить лампу у ворот", people[1], electric, electrician, "normal", "done", ""),
            ("Очистить ливневую решётку", people[2], outside, groundskeeper, "normal", "done", "Поворот к Берёзовой улице"),
        ]
        now = utcnow()
        for index, (description, resident, work_type, performer, priority, status, location) in enumerate(reversed(examples)):
            created = now - timedelta(minutes=(len(examples) - index) * 41)
            ticket = Ticket(description=description, resident=resident, work_type=work_type, performer=performer,
                            priority=priority, status=status, house=resident.house if not location else None,
                            place="area" if location else "home", location_note=location,
                            created_at=created, updated_at=created)
            if location == "Въезд в посёлок":
                ticket.latitude, ticket.longitude = 55.7212, 37.3194
            db.add(ticket)
            db.flush()
            db.add(TicketEvent(ticket_id=ticket.id, actor=resident.name, text="Заявка подана", at=created))
            if performer:
                db.add(TicketEvent(ticket_id=ticket.id, actor="Система",
                                   text=f"Назначен исполнитель: {performer.name}", at=created))
            if status != "new":
                db.add(TicketEvent(ticket_id=ticket.id, actor=performer.name,
                                   text=f"Статус изменён на «{STATUSES[status]}»", at=created))


if __name__ == "__main__":
    main()
