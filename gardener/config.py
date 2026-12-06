import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv
from sqlalchemy.engine import URL

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def database_url() -> str | URL:
    if host := os.getenv("GARDENER_POSTGRES_HOST"):
        return URL.create(
            "postgresql+psycopg",
            username=os.environ["POSTGRES_USER"],
            password=os.environ["POSTGRES_PASSWORD"],
            host=host,
            database=os.environ["POSTGRES_DB"],
        )
    return os.getenv("DATABASE_URL") or f"sqlite:///{(ROOT / 'gardener.db').as_posix()}"


def location_webapp_origin() -> str:
    try:
        url = urlsplit(os.getenv("TELEGRAM_WEBAPP_URL", "").strip())
        if (url.scheme == "https" and url.hostname and url.username is None
                and url.path in {"", "/"} and not (url.query or url.fragment)):
            return f"https://{url.netloc}"
    except ValueError:
        pass
    return ""


@dataclass(frozen=True)
class Settings:
    database_url: str | URL = database_url()
    admin_login: str = os.getenv("ADMIN_LOGIN", "admin")
    admin_password: str = os.getenv("ADMIN_PASSWORD", "")
    session_secret: str = os.getenv("SESSION_SECRET", "")
    secure_cookies: bool = os.getenv("SECURE_COOKIES", "1") != "0"
    bot_token: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    bot_username: str = os.getenv("TELEGRAM_BOT_USERNAME", "").strip().lstrip("@")
    telegram_proxy_url: str | None = os.getenv("TELEGRAM_PROXY_URL", "").strip() or None
    dispatcher_chat: str = os.getenv("TELEGRAM_DISPATCHER_CHAT_ID", "")
    webapp_origin: str = location_webapp_origin()


settings = Settings()
