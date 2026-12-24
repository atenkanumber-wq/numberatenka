"""
tg_checker.py — cek apakah nomor telepon TERDAFTAR di Telegram (untuk Get File admin/owner).

Bot Telegram biasa tidak bisa memeriksa nomor telepon, jadi modul ini memakai SATU AKUN TELEGRAM BIASA
(akun khusus, bukan akun utama) lewat library Telethon. Cara kerjanya: nomor dimasukkan sebagai kontak,
Telegram menjawab nomor mana yang punya akun, lalu kontak sementara itu dihapus lagi.

Pengaturan .env:
  TG_API_ID=...      dari https://my.telegram.org → API development tools
  TG_API_HASH=...
  TG_SESSION=tg_checker        (opsional) nama file sesi login
Pasang library:  pip install telethon   (atau tambahkan `telethon` ke requirements.txt)
Login sekali lewat bot (owner): /tglogin  → nomor HP akun pengecek → kode login → (sandi 2 langkah bila ada).

Semua fungsi publik sinkron dan aman dipanggil dari thread mana pun. Tidak ada yang mencetak API key / kode.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import threading
import time

log = logging.getLogger("tg_checker")

API_ID = os.getenv("TG_API_ID", "").strip()
API_HASH = os.getenv("TG_API_HASH", "").strip()
SESSION = os.getenv("TG_SESSION", "tg_checker").strip() or "tg_checker"
SESSION_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), SESSION)

CHUNK = 40                 # nomor per permintaan ke Telegram
CHUNK_DELAY = 1.5          # detik antar permintaan (hindari flood)
MAX_FLOOD_WAIT = 20        # tunggu FloodWait sampai segini detik; lebih lama → berhenti dan lapor
CALL_TIMEOUT = 120


class TgError(Exception):
    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code, self.message = code, message or code


def _digits(s) -> str:
    return re.sub(r"\D", "", str(s or ""))


class TgChecker:
    def __init__(self):
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._client = None
        self._lock = threading.Lock()
        self._login: dict = {}          # state login yang sedang berjalan: phone, hash
        self._ready_cache = (False, 0.0)

    # ------------------------------------------------------------ dasar
    def configured(self) -> bool:
        return bool(API_ID.isdigit() and API_HASH)

    def installed(self) -> bool:
        try:
            import telethon  # noqa: F401
            return True
        except ImportError:
            return False

    def _ensure_loop(self):
        with self._lock:
            if self._loop is None:
                self._loop = asyncio.new_event_loop()
                self._thread = threading.Thread(target=self._loop.run_forever, daemon=True, name="tg_checker")
                self._thread.start()

    def _run(self, coro, timeout=CALL_TIMEOUT):
        self._ensure_loop()
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return fut.result(timeout=timeout)
        except TgError:
            raise
        except TimeoutError as e:
            fut.cancel()
            raise TgError("timeout", "Telegram tidak merespons.") from e
        except Exception as e:
            if type(e).__name__ == "TimeoutError":
                raise TgError("timeout", "Telegram tidak merespons.") from e
            raise TgError("error", f"{type(e).__name__}: {e}") from e

    async def _get_client(self):
        if not self.installed():
            raise TgError("not_installed", "Library Telethon belum terpasang (pip install telethon).")
        if not self.configured():
            raise TgError("not_configured", "TG_API_ID / TG_API_HASH belum diisi di .env.")
        if self._client is None:
            from telethon import TelegramClient
            self._client = TelegramClient(SESSION_PATH, int(API_ID), API_HASH)
        if not self._client.is_connected():
            await self._client.connect()
        return self._client

    # ------------------------------------------------------------ status
    def is_ready(self) -> bool:
        """True kalau akun pengecek sudah login. Hasil disimpan 30 detik."""
        ok, t = self._ready_cache
        if time.time() - t < 30:
            return ok
        try:
            ok = bool(self._run(self._authorized(), timeout=20))
        except TgError:
            ok = False
        self._ready_cache = (ok, time.time())
        return ok

    async def _authorized(self):
        c = await self._get_client()
        return await c.is_user_authorized()

    def status_text(self) -> str:
        if not self.installed():
            return "❌ Telethon belum terpasang. Pasang dengan <code>pip install telethon</code> lalu restart bot."
        if not self.configured():
            return "❌ TG_API_ID / TG_API_HASH belum diisi di .env."
        if self.is_ready():
            try:
                me = self._run(self._me(), timeout=20)
            except TgError:
                me = ""
            return f"✅ Akun pengecek Telegram aktif{(' (' + me + ')') if me else ''}."
        return "⚠️ Akun pengecek Telegram belum login. Ketik /tglogin."

    async def _me(self):
        c = await self._get_client()
        me = await c.get_me()
        return ("@" + me.username) if getattr(me, "username", None) else str(getattr(me, "first_name", "") or "")

    # ------------------------------------------------------------ login
    def start_login(self, phone: str) -> None:
        phone = "+" + _digits(phone)
        if len(phone) < 8:
            raise TgError("bad_phone", "Nomor tidak valid. Contoh: +628123456789")
        self._run(self._start_login(phone))

    async def _start_login(self, phone):
        c = await self._get_client()
        if await c.is_user_authorized():
            raise TgError("already", "Akun pengecek sudah login.")
        try:
            sent = await c.send_code_request(phone)
        except Exception as e:
            raise TgError("send_code", self._friendly(e)) from e
        self._login = {"phone": phone, "hash": sent.phone_code_hash}

    def submit_code(self, code: str) -> str:
        """Return "ok" bila login selesai, atau "password" bila akun memakai sandi 2 langkah."""
        return self._run(self._submit_code(_digits(code)))

    async def _submit_code(self, code):
        if not self._login:
            raise TgError("no_login", "Belum ada proses login. Ketik /tglogin.")
        from telethon.errors import SessionPasswordNeededError
        c = await self._get_client()
        try:
            await c.sign_in(self._login["phone"], code, phone_code_hash=self._login["hash"])
        except SessionPasswordNeededError:
            return "password"
        except Exception as e:
            raise TgError("bad_code", self._friendly(e)) from e
        self._login = {}
        self._ready_cache = (True, time.time())
        return "ok"

    def submit_password(self, password: str) -> None:
        self._run(self._submit_password(password))

    async def _submit_password(self, password):
        c = await self._get_client()
        try:
            await c.sign_in(password=password)
        except Exception as e:
            raise TgError("bad_password", self._friendly(e)) from e
        self._login = {}
        self._ready_cache = (True, time.time())

    def logout(self) -> None:
        self._run(self._logout(), timeout=30)
        self._ready_cache = (False, time.time())

    async def _logout(self):
        c = await self._get_client()
        try:
            if await c.is_user_authorized():
                await c.log_out()
        finally:
            self._client = None

    @staticmethod
    def _friendly(e) -> str:
        n = type(e).__name__
        msg = {
            "PhoneNumberInvalidError": "Nomor HP tidak valid.",
            "PhoneNumberBannedError": "Nomor HP ini diblokir Telegram.",
            "PhoneCodeInvalidError": "Kode salah. Coba lagi.",
            "PhoneCodeExpiredError": "Kode kedaluwarsa. Ketik /tglogin untuk meminta kode baru.",
            "PasswordHashInvalidError": "Sandi 2 langkah salah.",
            "FloodWaitError": f"Terlalu sering mencoba, tunggu {getattr(e, 'seconds', '?')} detik.",
            "ApiIdInvalidError": "TG_API_ID / TG_API_HASH salah.",
        }.get(n)
        return msg or f"{n}: {e}"

    # ------------------------------------------------------------ cek nomor
    def check(self, numbers) -> dict:
        """{digits: True/False} untuk tiap nomor. Nomor yang tidak sempat dicek (flood/error) tidak dimasukkan.
        Raise TgError bila belum login / library tidak ada / gagal total."""
        nums = list(dict.fromkeys(d for d in (_digits(n) for n in numbers) if d))
        if not nums:
            return {}
        return self._run(self._check(nums), timeout=CALL_TIMEOUT + 30 * (len(nums) // CHUNK))

    async def _check(self, nums):
        from telethon.errors import FloodWaitError
        from telethon.tl.functions.contacts import DeleteContactsRequest, ImportContactsRequest
        from telethon.tl.types import InputPhoneContact
        c = await self._get_client()
        if not await c.is_user_authorized():
            raise TgError("not_logged_in", "Akun pengecek Telegram belum login (/tglogin).")
        out: dict = {}
        for i in range(0, len(nums), CHUNK):
            part = nums[i:i + CHUNK]
            contacts = [InputPhoneContact(client_id=k, phone="+" + d, first_name="chk", last_name=str(k))
                        for k, d in enumerate(part)]
            for attempt in range(2):
                try:
                    res = await c(ImportContactsRequest(contacts))
                    break
                except FloodWaitError as e:
                    if e.seconds > MAX_FLOOD_WAIT or attempt == 1:
                        if out:
                            log.warning("Telegram flood %ss, hasil sebagian (%d nomor)", e.seconds, len(out))
                            return out
                        raise TgError("flood", f"Telegram membatasi pengecekan, tunggu {e.seconds} detik.") from e
                    await asyncio.sleep(e.seconds + 1)
            found_ids, ids = set(), []
            for imp in getattr(res, "imported", []) or []:
                found_ids.add(imp.client_id)
                ids.append(imp.user_id)
            for k, d in enumerate(part):
                out[d] = k in found_ids
            if ids:                              # hapus kontak sementara supaya daftar kontak akun pengecek tetap bersih
                try:
                    await c(DeleteContactsRequest(id=ids))
                except Exception as e:
                    log.warning("gagal menghapus kontak sementara: %s", e)
            if i + CHUNK < len(nums):
                await asyncio.sleep(CHUNK_DELAY)
        return out


_inst: TgChecker | None = None


def get_tg() -> TgChecker:
    global _inst
    if _inst is None:
        _inst = TgChecker()
    return _inst
