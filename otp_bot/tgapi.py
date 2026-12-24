"""Client Telegram Bot API minimal (hanya butuh `requests`)."""
import logging

import requests
import socket


log = logging.getLogger("tg")


# Panel ini tidak punya jalur IPv6: api.telegram.org juga punya alamat IPv6, jadi koneksi gagal 'Network is unreachable'.
# Untuk host Telegram saja, buang alamat IPv6 supaya selalu lewat IPv4.
_orig_getaddrinfo = socket.getaddrinfo


def _ipv4_telegram(host, port, family=0, *args, **kwargs):
    res = _orig_getaddrinfo(host, port, family, *args, **kwargs)
    if host == "api.telegram.org":
        v4 = [r for r in res if r[0] == socket.AF_INET]
        # 149.154.167.220 terbukti bisa dijangkau dari panel ini; alamat DNS IPv4 jadi cadangan
        pinned = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("149.154.167.220", port))]
        return pinned + v4
    return res


socket.getaddrinfo = _ipv4_telegram

class TgError(Exception):
    def __init__(self, description: str, code: int | None = None, retry_after: int | None = None):
        super().__init__(description)
        self.description = description
        self.code = code
        self.retry_after = retry_after


class Tg:
    def __init__(self, token: str, base: str = "https://api.telegram.org"):
        self.url = f"{base}/bot{token}/"
        self.http = requests.Session()

    def call(self, method: str, _timeout: float = 30, **params):
        r = self.http.post(self.url + method, json=params, timeout=_timeout)
        try:
            data = r.json()
        except ValueError:
            raise TgError(f"Respon bukan JSON (HTTP {r.status_code})", r.status_code)
        if not data.get("ok"):
            retry = (data.get("parameters") or {}).get("retry_after")
            raise TgError(data.get("description", "unknown"), data.get("error_code"), retry)
        return data["result"]

    def get_updates(self, offset: int, poll_timeout: int = 25):
        return self.call(
            "getUpdates",
            _timeout=poll_timeout + 10,
            offset=offset,
            timeout=poll_timeout,
            allowed_updates=["message", "callback_query", "chat_join_request"],
        )

    def send_message(self, chat_id, text, **kw):
        return self.call("sendMessage", chat_id=chat_id, text=text, parse_mode="HTML", **kw)

    def edit_message(self, chat_id, message_id, text, **kw):
        return self.call(
            "editMessageText", chat_id=chat_id, message_id=message_id, text=text, parse_mode="HTML", **kw
        )

    def answer_callback(self, callback_id, text: str = "", alert: bool = False):
        try:
            self.call("answerCallbackQuery", callback_query_id=callback_id, text=text, show_alert=alert)
        except TgError as e:  # callback kedaluwarsa: abaikan
            log.debug("answerCallbackQuery gagal: %s", e)

    def send_document(self, chat_id, filename: str, content: bytes, caption: str = ""):
        r = self.http.post(
            self.url + "sendDocument",
            data={"chat_id": chat_id, "caption": caption},
            files={"document": (filename, content)},
            timeout=60,
        )
        data = r.json()
        if not data.get("ok"):
            raise TgError(data.get("description", "unknown"), data.get("error_code"))
        return data["result"]
