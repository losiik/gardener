import hmac
import json
import re
from time import time
from urllib.parse import parse_qsl

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .bot import lookup_account, save_location
from .config import ROOT, settings
from .db import write_session
from .models import Draft, Resident

router = APIRouter()
WEB = ROOT / "gardener" / "web"


class LocationForm(BaseModel):
    init_data: str = Field(min_length=1, max_length=8192)
    draft: str = Field(pattern=r"^[a-f0-9]{10}$")
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)


def telegram_user(init_data: str, token: str) -> int:
    try:
        pairs = parse_qsl(init_data, strict_parsing=True, max_num_fields=32)
        fields = dict(pairs)
        if len(pairs) != len(fields):
            raise ValueError
        signature = fields.pop("hash")
        if not re.fullmatch(r"[0-9a-f]{64}", signature):
            raise ValueError
        data = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
        secret = hmac.digest(b"WebAppData", token.encode(), "sha256")
        if not hmac.compare_digest(signature, hmac.digest(secret, data.encode(), "sha256").hex()):
            raise ValueError
        if not -30 <= time() - int(fields["auth_date"]) <= 600:
            raise ValueError
        user = json.loads(fields["user"])
        user_id = user.get("id") if isinstance(user, dict) else None
        if type(user_id) is not int or not 0 < user_id < 2**63:
            raise ValueError
        return user_id
    except (KeyError, ValueError) as exc:
        raise HTTPException(401, "Откройте кнопку геолокации заново в чате с ботом.") from exc


@router.get("/telegram/location")
def location_page():
    return FileResponse(WEB / "telegram-location.html", headers={
        "Content-Security-Policy": "default-src 'none'; script-src 'self' https://telegram.org; "
                                   "style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'",
        "Referrer-Policy": "no-referrer",
    })


@router.get("/telegram/location.js")
def location_script():
    return FileResponse(WEB / "telegram-location.js", media_type="text/javascript")


@router.post("/api/telegram/location")
def submit_location(form: LocationForm):
    if not settings.webapp_origin or not settings.bot_token:
        raise HTTPException(503, "Напишите место происшествия в чате с ботом.")
    user = telegram_user(form.init_data, settings.bot_token)
    with write_session() as db:
        resident = lookup_account(db, Resident, user, lock=True)
        draft = db.get(Draft, user) if resident else None
        if draft is None or draft.data.get("nonce") != form.draft:
            raise HTTPException(409, "Откройте текущую заявку в чате с ботом.")
        place = {"latitude": form.latitude, "longitude": form.longitude}
        if draft.step == "location":
            save_location(db, draft, **place)
        elif any(draft.data.get(key) != value for key, value in place.items()):
            raise HTTPException(409, "Место уже указано. Продолжите оформление в чате с ботом.")
    return {"ok": True}
