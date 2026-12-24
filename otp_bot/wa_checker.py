"""
wa_checker.py — WA Checker TANPA Z-API (versi pairing per user).

Bicara dengan layanan lokal wa_service.js (Baileys). Setiap user Telegram
menautkan WhatsApp-nya sendiri lewat kode pairing, lalu pengecekan nomor
memakai WhatsApp milik user tersebut.

Hanya memakai library bawaan Python. Tidak bergantung ke library Telegram mana pun,
jadi bisa dipakai di bot dengan sistem polling sendiri.

.env (opsional):
  WA_SERVICE_URL=http://127.0.0.1:3210
  WA_SERVICE_SECRET=            (isi sama dengan di wa_service.js kalau dipakai)

Pemakaian singkat:
  wa = get_checker()
  wa.is_linked(user_id)                      -> True/False
  code = wa.pair(user_id, "6281234567890")   -> "ABCD-EFGH"  (raise WaError kalau gagal)
  ok = await wa.wait_connected(user_id)      -> True kalau user sudah memasukkan kode
  res = await wa.check(user_id, teks, progress=fn)   -> CheckResult
  wa.logout(user_id)
"""

from __future__ import annotations

import asyncio
import html
import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, Optional

# ID Telegram owner: WA Checker owner tetap mode manual, user lain mode otomatis (warna tombol).
# Bisa ditimpa lewat .env OWNER_ID (pisahkan koma kalau lebih dari satu).
OWNER_IDS = {int(x) for x in os.getenv("OWNER_ID", "9091742194").replace(" ", "").split(",") if x.isdigit()}


def is_owner(user_id) -> bool:
    try:
        return int(user_id) in OWNER_IDS
    except (TypeError, ValueError):
        return False


DEFAULT_COUNTRY_CODE = "62"
MIN_LEN, MAX_LEN = 10, 15
CHUNK = 20               # nomor per request ke layanan lokal (untuk progress bar)
MAX_NUMBERS = 5000
CACHE_TTL = 30 * 60


# ================================================================ normalisasi

def normalize_number(raw: str, country_code: str = DEFAULT_COUNTRY_CODE) -> Optional[str]:
    """+62 / 08xx / 8xx / 0062 / spasi / strip -> 628xx. None kalau tidak valid."""
    s = raw.strip()
    if not s:
        return None
    had_plus = s.startswith("+")
    digits = re.sub(r"\D", "", s)
    if not digits:
        return None
    if digits.startswith("00"):
        digits = digits[2:]
    elif not had_plus:
        if digits.startswith("0"):
            digits = country_code + digits[1:]
        elif country_code == "62" and digits.startswith("8"):
            digits = country_code + digits
    if not (MIN_LEN <= len(digits) <= MAX_LEN):
        return None
    return digits


def parse_numbers(text: str, country_code: str = DEFAULT_COUNTRY_CODE):
    """Return (valid_unik, tidak_valid, jumlah_duplikat)."""
    parts = re.split(r"[\n,;\t|]+|\s{2,}", text)
    valid, invalid, seen, dup = [], [], set(), 0
    for p in parts:
        p = p.strip()
        if not p or not re.search(r"\d", p):
            continue
        n = normalize_number(p, country_code)
        if n is None:
            invalid.append(p)
        elif n in seen:
            dup += 1
        else:
            seen.add(n)
            valid.append(n)
    return valid, invalid, dup


# ================================================================ hasil

@dataclass
class CheckResult:
    registered: list = field(default_factory=list)
    not_registered: list = field(default_factory=list)
    failed: list = field(default_factory=list)
    invalid: list = field(default_factory=list)
    duplicates: int = 0
    error_reason: Optional[str] = None
    error_code: Optional[str] = None   # "not_linked" -> tampilkan lagi menu pairing
    seconds: float = 0.0

    @property
    def checked(self) -> int:
        return len(self.registered) + len(self.not_registered)

    @property
    def total(self) -> int:
        return self.checked + len(self.failed)

    @property
    def needs_pairing(self) -> bool:
        return self.error_code in ("not_linked", "logged_out")


class WaError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


ERROR_TEXT = {
    "not_linked": "WhatsApp kamu belum ditautkan. Tekan WA Checker untuk pairing.",
    "logged_out": "WhatsApp kamu sudah terputus (logout dari HP). Silakan pairing ulang.",
    "timeout": "WhatsApp tidak merespons. Coba lagi sebentar.",
    "busy": "Pengecekan sebelumnya masih berjalan, tunggu sampai selesai.",
    "server_busy": "Server sedang penuh, coba beberapa saat lagi.",
    "pair_failed": "Gagal meminta kode pairing. Pastikan nomor benar lalu coba lagi.",
    "service_down": "Layanan WhatsApp sedang mati. Hubungi admin.",
}


# ================================================================ client

class WaLocal:
    def __init__(self, base_url: Optional[str] = None, secret: Optional[str] = None):
        self.base = (base_url or os.getenv("WA_SERVICE_URL", "http://127.0.0.1:3210")).rstrip("/")
        self.secret = secret if secret is not None else os.getenv("WA_SERVICE_SECRET", "")
        self._cache: dict = {}

    def _call(self, method: str, path: str, payload=None, timeout: float = 90):
        data = json.dumps(payload).encode() if payload is not None else None
        headers = {"Content-Type": "application/json"}
        if self.secret:
            headers["X-WA-Secret"] = self.secret
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read().decode() or "{}")
            except Exception:
                body = {}
            code = body.get("error") or f"http_{e.code}"
            raise WaError(code, ERROR_TEXT.get(code) or body.get("message") or f"Error HTTP {e.code}")
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
            raise WaError("service_down", ERROR_TEXT["service_down"])

    # ---- sinkron
    def status(self, user_id) -> dict:
        from urllib.parse import quote
        return self._call("GET", f"/status?user={quote(str(user_id))}", timeout=10)

    def is_linked(self, user_id) -> bool:
        try:
            return self.status(user_id).get("status") in ("connected", "idle", "connecting")
        except WaError:
            return False

    def linked_phone(self, user_id) -> Optional[str]:
        try:
            return self.status(user_id).get("phone")
        except WaError:
            return None

    def pair(self, user_id, phone_text: str) -> str:
        """Minta kode pairing untuk nomor WhatsApp user. Return 'ABCD-EFGH'."""
        phone = normalize_number(phone_text)
        if not phone:
            raise WaError("bad_request", "Nomor tidak valid. Contoh: 6281234567890")
        return self._call("POST", "/pair", {"user": str(user_id), "phone": phone}, timeout=45)["code"]

    def logout(self, user_id) -> None:
        self._call("POST", "/logout", {"user": str(user_id)}, timeout=20)

    # ---- async (dijalankan di thread supaya bot tidak macet)
    async def wait_connected(self, user_id, timeout: float = 180, interval: float = 3) -> bool:
        """Tunggu sampai user memasukkan kode pairing di HP-nya."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            await asyncio.sleep(interval)
            try:
                st = (await asyncio.to_thread(self.status, user_id)).get("status")
            except WaError:
                continue
            if st == "connected":
                return True
            if st in ("none", "logged_out"):
                return False
        return False

    async def check(self, user_id, text_or_numbers, progress: Optional[Callable] = None) -> CheckResult:
        t0 = time.monotonic()
        text = text_or_numbers if isinstance(text_or_numbers, str) else "\n".join(text_or_numbers)
        numbers, invalid, dup = parse_numbers(text)
        res = CheckResult(invalid=invalid, duplicates=dup)
        if not numbers:
            return res
        if len(numbers) > MAX_NUMBERS:
            res.failed = numbers
            res.error_reason = f"Maksimal {MAX_NUMBERS} nomor sekali cek."
            return res

        now = time.time()
        todo = []
        for n in numbers:
            hit = self._cache.get(n)
            if hit and now - hit[1] < CACHE_TTL:
                (res.registered if hit[0] else res.not_registered).append(n)
            else:
                todo.append(n)

        done = len(numbers) - len(todo)
        for i in range(0, len(todo), CHUNK):
            chunk = todo[i:i + CHUNK]
            try:
                data = await asyncio.to_thread(
                    self._call, "POST", "/check", {"user": str(user_id), "phones": chunk})
                got = {r["phone"]: bool(r["exists"]) for r in data.get("results", [])}
                for n in chunk:
                    if n in got:
                        self._cache[n] = (got[n], time.time())
                        (res.registered if got[n] else res.not_registered).append(n)
                    else:
                        res.failed.append(n)
            except WaError as e:
                res.error_reason, res.error_code = str(e), e.code
                res.failed.extend(todo[i:])   # berhenti, sisanya dianggap gagal
                break
            done += len(chunk)
            if progress:
                r = progress(done, len(numbers))
                if asyncio.iscoroutine(r):
                    await r
        res.seconds = time.monotonic() - t0
        return res

    def check_sync(self, user_id, text_or_numbers) -> CheckResult:
        return asyncio.run(self.check(user_id, text_or_numbers))


_wa: Optional[WaLocal] = None


def get_checker() -> WaLocal:
    global _wa
    if _wa is None:
        _wa = WaLocal()
    return _wa


# ================================================================ teks & tombol
# Tombol dalam format Bot API mentah (reply_markup), cocok untuk bot polling sendiri.

PAIRING_PROMPT = (
    "📲 <b>WA CHECKER — PAIRING</b>\n\n"
    "Masukkan <b>nomor WhatsApp kamu</b> untuk connect ke bot.\n\n"
    "<blockquote>Format: <code>628xxxxxxxxxx</code>\n(tanpa +, mulai dari kode negara)</blockquote>\n\n"
    "Bot akan kirim <b>kode pairing 8 digit</b> — masukkan di WhatsApp kamu:\n"
    "<i>WhatsApp → Perangkat Tertaut → Tautkan Perangkat → Tautkan dengan Nomor Telepon</i>\n\n"
    "🔒 <i>WhatsApp kamu hanya dipakai untuk cek nomor. Pesan kamu tidak dibaca atau disimpan, "
    "dan bisa diputus kapan saja.</i>"
)

PAIRING_KEYBOARD = {"inline_keyboard": [[{"text": "❌ Batal", "callback_data": "wac:cancel"}]]}


def pairing_code_text(code: str, phone: str) -> str:
    return (
        "🔑 <b>KODE PAIRING</b>\n\n"
        f"<code>{html.escape(code)}</code>\n\n"
        f"Untuk nomor: <code>{html.escape(phone)}</code>\n\n"
        "Cara memasukkan:\n"
        "1. Buka <b>WhatsApp</b> di HP\n"
        "2. Ketuk ⋮ → <b>Perangkat Tertaut</b> → <b>Tautkan Perangkat</b>\n"
        "3. Pilih <b>Tautkan dengan nomor telepon saja</b>\n"
        "4. Masukkan kode di atas\n\n"
        "⏳ Kode berlaku sekitar 3 menit. Bot akan memberi tahu kalau sudah terhubung."
    )


PAIRING_CODE_KEYBOARD = {"inline_keyboard": [
    [{"text": "🔁 Minta kode baru", "callback_data": "wac:repair"}],
    [{"text": "❌ Batal", "callback_data": "wac:cancel"}],
]}


def connected_text(phone: Optional[str]) -> str:
    p = f" (<code>{html.escape(phone)}</code>)" if phone else ""
    return ("✅ <b>WhatsApp terhubung</b>" + p + "\n\n"
            "Sekarang kirim nomor yang mau dicek, satu per baris atau dipisah koma "
            f"(maks {MAX_NUMBERS} nomor), atau kirim file .txt.")


PAIRING_FAILED_TEXT = ("⌛ <b>Pairing belum berhasil</b>\n"
                       "Kode kedaluwarsa atau belum dimasukkan. Tekan WA Checker untuk mencoba lagi.")


def checker_menu_text(phone: Optional[str]) -> str:
    p = f"<code>{html.escape(phone)}</code>" if phone else "terhubung"
    return ("📲 <b>WA Checker</b>\n"
            f"WhatsApp: {p} ✅\n\n"
            "Kirim nomor yang mau dicek (format bebas: +62 / 08 / 62), satu per baris "
            f"atau dipisah koma, maks {MAX_NUMBERS} nomor. Bisa juga kirim file .txt.")


CHECKER_MENU_KEYBOARD = {"inline_keyboard": [
    [{"text": "🔌 Putuskan WhatsApp", "callback_data": "wac:logout"}],
    [{"text": "❌ Tutup", "callback_data": "wac:cancel"}],
]}

LOGOUT_TEXT = "🔌 WhatsApp kamu sudah diputus dari bot. Tekan WA Checker untuk menautkan lagi."


# ================================================================ mode otomatis (seperti ZTEX BOT)
# Untuk user biasa: setelah WhatsApp tertaut, setiap Get Number / Change Number
# otomatis dicek, dan tombol nomor diberi warna:
#   biru  (style "primary") = terdaftar di WhatsApp (seperti ZTEX BOT)
#   merah (style "danger")  = tidak terdaftar
#   tanpa style (abu/default) = gagal dicek
# Field "style" butuh Bot API 9.4+. Aplikasi Telegram versi lama menampilkan warna default.

STYLE_REGISTERED = "primary"
STYLE_NOT_REGISTERED = "danger"

WA_AUTO_ACTIVE_TEXT = (
    "✅ <b>WA CHECKER AKTIF!</b>\n\n"
    "WhatsApp kamu berhasil terhubung ke bot.\n\n"
    "Setiap <b>Get Number</b> atau <b>Change Number</b>, bot otomatis cek status WhatsApp nomor.\n\n"
    "<b>Warna tombol nomor:</b>\n"
    "🟦 Biru = Terdaftar di WhatsApp\n"
    "🟥 Merah = Tidak terdaftar"
)

WA_AUTO_CHECKING_TEXT = "⏳ <b>Mohon tunggu, sedang memeriksa status WhatsApp nomor…</b>"


async def number_status(user_id, numbers) -> dict:
    """Cek daftar nomor milik Get Number. Return {nomor_asli: True/False/None}.
    None = gagal dicek (tombol dibiarkan warna default). Tidak pernah raise."""
    out = {n: None for n in numbers}
    norm = {}
    for n in numbers:
        k = normalize_number(str(n))
        if k:
            norm[k] = n
    if not norm:
        return out
    try:
        res = await get_checker().check(user_id, list(norm))
    except Exception:
        return out
    for k in res.registered:
        out[norm[k]] = True
    for k in res.not_registered:
        out[norm[k]] = False
    return out


def style_button(button: dict, status) -> dict:
    """Beri warna ke 1 tombol inline (dict Bot API). status: True/False/None."""
    b = dict(button)
    b.pop("style", None)
    if status is True:
        b["style"] = STYLE_REGISTERED
    elif status is False:
        b["style"] = STYLE_NOT_REGISTERED
        # seperti ZTEX: nomor tidak terdaftar tanpa ikon WhatsApp
        b.pop("icon_custom_emoji_id", None)
        b["text"] = re.sub(r"^\s*(?:🟢|💬|📞|☎️|📱|✅)\s*", "", b.get("text", ""))
    return b


def wa_auto_button(on: bool = True) -> dict:
    return {"text": "WA CHECKER ON" if on else "WA CHECKER OFF",
            "callback_data": "wac:auto", **({"style": "primary"} if on else {})}


def wa_auto_menu_text(phone) -> str:
    p = f"<code>{html.escape(phone)}</code>" if phone else "terhubung"
    return ("📲 <b>WA CHECKER AKTIF</b>\n\n"
            f"Akun WhatsApp kamu ({p}) sudah terhubung.\n"
            "Setiap Get Number otomatis cek status WA.\n\n"
            "<b>Warna tombol nomor:</b>\n🟦 Biru = Terdaftar\n🟥 Merah = Tidak terdaftar")


WA_AUTO_MENU_KEYBOARD = {"inline_keyboard": [
    [{"text": "🔌 Putuskan WhatsApp", "callback_data": "wac:logout", "style": "danger"}],
    [{"text": "❌ Tutup", "callback_data": "wac:cancel"}],
]}
