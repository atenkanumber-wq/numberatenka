"""
wa_ztex.py — WA Checker otomatis gaya ZTEX BOT.

Cara kerja: setiap pesan bot yang berisi TOMBOL NOMOR (misal hasil Get Number,
Change Number, update "Last sync") otomatis diperiksa sebelum dikirim ke Telegram:
  🟦 biru  + ikon WhatsApp  = nomor terdaftar di WhatsApp
  🟥 merah tanpa ikon       = tidak terdaftar
Tombol "WA CHECKER" berubah jadi "WA CHECKER ON".
Hanya berlaku untuk user yang WhatsApp-nya sudah tertaut (pairing) di wa_service.js.
Tidak perlu menekan tombol apa pun.

PASANG CUKUP DI SATU TEMPAT — fungsi yang mengirim request ke Telegram Bot API:

    from wa_ztex import ztex_payload            # bot sinkron (requests)
    # atau: from wa_ztex import ztex_payload_async   (bot async)

    def tg(method, payload):                    # fungsi lama bot kamu
        payload = ztex_payload(method, payload) # <-- tambahkan 1 baris ini
        return requests.post(f"{API}/{method}", json=payload).json()

Aman: kalau WhatsApp user belum tertaut, layanan mati, atau cek > batas waktu,
pesan dikirim apa adanya (tanpa warna). Hasil cek disimpan 30 menit, jadi update
"Last sync" tidak mengecek ulang dan warnanya tidak hilang.

.env opsional:
  WA_ZTEX_TIMEOUT=12            batas waktu cek (detik)
  WA_ICON_TEXT=🟢               ikon di depan nomor terdaftar (kosongkan untuk tanpa ikon)
  WA_ICON_CUSTOM_EMOJI_ID=      id custom emoji logo WhatsApp (kalau bot kamu bisa pakai)
  WA_ZTEX_OWNER=1               1 = owner juga dapat warna otomatis, 0 = tidak
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutTimeout

from wa_checker import get_checker, is_owner, normalize_number, WaError

log = logging.getLogger("wa_ztex")

TIMEOUT = float(os.getenv("WA_ZTEX_TIMEOUT", "12"))
ICON_TEXT = os.getenv("WA_ICON_TEXT", "🟢")
ICON_EMOJI_ID = os.getenv("WA_ICON_CUSTOM_EMOJI_ID", "").strip()
FOR_OWNER = os.getenv("WA_ZTEX_OWNER", "1") != "0"
CACHE_TTL = 30 * 60
LINK_TTL = 60          # status tertaut di-cache 60 detik

METHODS = {"sendMessage", "editMessageText", "editMessageReplyMarkup",
           "editMessageCaption", "sendPhoto"}

# tombol nomor: isinya (selain ikon) cuma nomor telepon, mis. "📋 +6283172050405"
_PHONE_RE = re.compile(r"\+?\d[\d \-]{8,17}\d")
_SKIP_WORDS = re.compile(r"salin|copy|change|ganti|cek|otp|checker|group|country|bermasalah",
                         re.I)
_WA_BTN_RE = re.compile(r"wa\s*checker", re.I)
_OLD_ICONS = re.compile(r"^[\s🟢💬📱✅📞☎️]+")

_cache: dict = {}        # nomor -> (terdaftar?, waktu)
_linked: dict = {}       # user -> (tertaut?, waktu)
_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="wa_ztex")


# ------------------------------------------------------------------ deteksi
def _button_phone(btn: dict):
    """Return nomor (digits) kalau tombol ini tombol nomor, selain itu None."""
    text = str(btn.get("text", ""))
    if _SKIP_WORDS.search(text):
        return None
    m = _PHONE_RE.search(text)
    if not m:
        ct = btn.get("copy_text")
        m = _PHONE_RE.search(str(ct.get("text", ""))) if isinstance(ct, dict) else None
        if not m:
            return None
    rest = text.replace(m.group(0), "") if m.group(0) in text else ""
    if re.search(r"[A-Za-z]{3,}", rest):          # ada kata lain -> bukan tombol nomor
        return None
    return normalize_number(m.group(0)) or re.sub(r"\D", "", m.group(0))


def _target_user(payload: dict):
    chat = payload.get("chat_id")
    try:
        cid = int(chat)
    except (TypeError, ValueError):
        return None
    return cid if cid > 0 else None          # hanya chat pribadi


def _keyboard(payload: dict):
    rm = payload.get("reply_markup")
    if isinstance(rm, str):
        try:
            rm = json.loads(rm)
        except ValueError:
            return None, False
        return rm, True
    return rm, False


# ------------------------------------------------------------------ cek
def _is_linked(user) -> bool:
    now = time.time()
    hit = _linked.get(user)
    if hit and now - hit[1] < LINK_TTL:
        return hit[0]
    try:
        ok = get_checker().status(user).get("status") in ("connected", "idle", "connecting")
    except WaError:
        ok = False
    _linked[user] = (ok, now)
    return ok


def _check_sync(user, phones) -> dict:
    now = time.time()
    out, todo = {}, []
    for p in phones:
        hit = _cache.get(p)
        if hit and now - hit[1] < CACHE_TTL:
            out[p] = hit[0]
        else:
            todo.append(p)
    if todo:
        data = get_checker()._call("POST", "/check", {"user": str(user), "phones": todo},
                                   timeout=TIMEOUT)
        with _lock:
            for r in data.get("results", []):
                out[r["phone"]] = bool(r["exists"])
                _cache[r["phone"]] = (bool(r["exists"]), time.time())
    return out


def _restyle(rm: dict, status: dict) -> dict:
    rm = copy.deepcopy(rm)
    for row in rm.get("inline_keyboard", []):
        for i, btn in enumerate(row):
            if not isinstance(btn, dict):
                continue
            if _WA_BTN_RE.search(str(btn.get("text", ""))) and "ON" not in str(btn.get("text", "")):
                nb = dict(btn); nb["text"] = "WA CHECKER ON"; nb["style"] = "primary"
                row[i] = nb
                continue
            p = _button_phone(btn)
            if not p or p not in status:
                continue
            nb = dict(btn)
            base = _OLD_ICONS.sub("", str(nb.get("text", "")))
            nb.pop("icon_custom_emoji_id", None)
            if status[p]:
                nb["style"] = "primary"
                if ICON_EMOJI_ID:
                    nb["icon_custom_emoji_id"] = ICON_EMOJI_ID
                    nb["text"] = base
                else:
                    nb["text"] = f"{ICON_TEXT} {base}".strip() if ICON_TEXT else base
            else:
                nb["style"] = "danger"
                nb["text"] = base
            row[i] = nb
    return rm


def _prepare(method: str, payload: dict):
    """Return (user, rm, was_str, phones) atau None kalau tidak perlu diproses."""
    if method not in METHODS or not isinstance(payload, dict):
        return None
    user = _target_user(payload)
    if not user or (not FOR_OWNER and is_owner(user)):
        return None
    rm, was_str = _keyboard(payload)
    if not isinstance(rm, dict) or "inline_keyboard" not in rm:
        return None
    phones = []
    for row in rm["inline_keyboard"]:
        for btn in row:
            if isinstance(btn, dict):
                p = _button_phone(btn)
                if p and p not in phones:
                    phones.append(p)
    if not phones:
        return None
    return user, rm, was_str, phones


def _finish(payload, rm, was_str, status):
    new_rm = _restyle(rm, status)
    out = dict(payload)
    out["reply_markup"] = json.dumps(new_rm, ensure_ascii=False) if was_str else new_rm
    return out


# ------------------------------------------------------------------ API publik
def ztex_payload(method: str, payload: dict) -> dict:
    """Untuk bot sinkron. Panggil tepat sebelum request ke Telegram. Tidak pernah error."""
    try:
        prep = _prepare(method, payload)
        if not prep:
            return payload
        user, rm, was_str, phones = prep
        if not _is_linked(user):
            return payload
        status = _pool.submit(_check_sync, user, phones).result(timeout=TIMEOUT + 1)
        return _finish(payload, rm, was_str, status)
    except (FutTimeout, WaError) as e:
        log.info("wa_ztex dilewati: %s", e)
    except Exception:
        log.exception("wa_ztex error")
    return payload


async def ztex_payload_async(method: str, payload: dict) -> dict:
    """Untuk bot async. `payload = await ztex_payload_async(method, payload)`."""
    try:
        prep = _prepare(method, payload)
        if not prep:
            return payload
        user, rm, was_str, phones = prep
        if not await asyncio.to_thread(_is_linked, user):
            return payload
        status = await asyncio.wait_for(asyncio.to_thread(_check_sync, user, phones), TIMEOUT + 1)
        return _finish(payload, rm, was_str, status)
    except (asyncio.TimeoutError, WaError) as e:
        log.info("wa_ztex dilewati: %s", e)
    except Exception:
        log.exception("wa_ztex error")
    return payload


def forget_user(user) -> None:
    """Panggil setelah user pairing / logout supaya status tertaut dibaca ulang."""
    _linked.pop(user, None)
