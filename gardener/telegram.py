import logging

import httpx

# HTTPX's request URL contains the Bot API token.
logging.getLogger("httpx").setLevel(logging.WARNING)


class TelegramProxyError(ValueError):
    pass


def telegram_client(*, timeout: float, proxy_url: str | None) -> httpx.Client:
    try:
        proxy = httpx.Proxy(proxy_url) if proxy_url else None
        if proxy is not None and not proxy.url.host:
            raise ValueError
        return httpx.Client(timeout=timeout, proxy=proxy, trust_env=False)
    except (ValueError, httpx.InvalidURL, ImportError):
        raise TelegramProxyError("Проверьте TELEGRAM_PROXY_URL и зависимости HTTPX.") from None


class TelegramError(Exception):
    def __init__(self, code=0, retry_after=0):
        self.code = code
        self.retry_after = retry_after
        super().__init__(f"Telegram API: HTTP {code}" if code else "Telegram API: недоступен")


class Telegram:
    def __init__(self, token, client):
        self.token = token
        self.client = client

    def call(self, method, **payload):
        try:
            response = self.client.post(f"https://api.telegram.org/bot{self.token}/{method}", json=payload)
            data = response.json()
        except (httpx.HTTPError, ValueError):
            raise TelegramError() from None
        if not data.get("ok"):
            raise TelegramError(data.get("error_code", response.status_code),
                                data.get("parameters", {}).get("retry_after", 0))
        return data["result"]

    def photo(self, file_id):
        path = self.call("getFile", file_id=file_id).get("file_path")
        if not path:
            raise TelegramError(404)
        try:
            response = self.client.get(f"https://api.telegram.org/file/bot{self.token}/{path}")
            response.raise_for_status()
        except httpx.HTTPError:
            raise TelegramError() from None
        return response.content
