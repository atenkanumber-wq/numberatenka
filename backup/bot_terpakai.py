"""Bot Telegram nomor virtual + OTP.  Jalankan:  python bot.py"""
import asyncio
import atexit
import glob
import html
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import threading
import time
import urllib.request
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import config
from countries import flag, name_of_iso
from db import DB
from gate import Gate
from groupfeed import GroupFeed
from providers import Provider, ProviderError, make_provider
from tgapi import Tg, TgError
from wa_checker import (CHECKER_MENU_KEYBOARD, LOGOUT_TEXT, MAX_NUMBERS, PAIRING_CODE_KEYBOARD,
                        PAIRING_FAILED_TEXT, PAIRING_KEYBOARD, PAIRING_PROMPT, CheckResult, WaError,
                        checker_menu_text, connected_text, get_checker, normalize_number,
                        pairing_code_text, parse_numbers)
from wa_checker import (OWNER_IDS, WA_AUTO_ACTIVE_TEXT, WA_AUTO_CHECKING_TEXT, WA_AUTO_MENU_KEYBOARD,
                        is_owner, wa_auto_menu_text)
from wa_view import bar, build_file, format_report, pct, result_markup

# WA Checker otomatis gaya ZTEX (user biasa): nomor terdaftar biru + ikon, tidak terdaftar merah
WA_ICON = os.getenv("WA_ICON_TEXT", "🟢")
WA_AUTO_TIMEOUT = float(os.getenv("WA_AUTO_TIMEOUT", "12"))   # detik maksimal cek saat Get Number
WA_NUM_TTL = 30 * 60      # hasil cek nomor disimpan 30 menit
WA_LINK_TTL = 60          # status tertaut disimpan 60 detik

log = logging.getLogger("bot")

# ----------------------------------------------------------------- util UI
BLUE, GREEN, RED = "primary", "success", "danger"


def btn(text, style=None, **kw):
    b = {"text": text, **kw}
    if style and config.BUTTON_STYLE:
        b["style"] = style  # warna tombol (Bot API 9.4+); diabaikan klien lama
    return b


def now_str() -> str:
    return datetime.now(config.TIMEZONE).strftime("%H:%M:%S")


def ts(t: float) -> str:
    return datetime.fromtimestamp(t, config.TIMEZONE).strftime("%H:%M:%S")


def mask(number: str) -> str:
    return number[:-6] + "***" + number[-3:] if len(number) > 9 else number


def esc(s) -> str:
    return html.escape(str(s))


def copy_all(numbers: list[str], limit: int = 256) -> str:
    """Gabungkan nomor per baris untuk tombol salin. Telegram membatasi copy_text maks 256 karakter."""
    out, size = [], 0
    for n in numbers:
        if size + len(n) + (1 if out else 0) > limit:
            break
        out.append(n)
        size += len(n) + (1 if len(out) > 1 else 0)
    return "\n".join(out)


def country_label(code: str) -> str:
    """Kode negara internal → nama tampilan. Kode tak dikenal 'P261' → '+261'."""
    if len(code) > 1 and code[0] == "P" and code[1:].isdigit():
        return "+" + code[1:]
    return name_of_iso(code) if len(code) == 2 else code


def stock_label(c) -> str:
    return f"{c.name} ({c.stock})" if c.stock else c.name  # range manual (stok 0) tampil tanpa angka


GUIDE_SHORT = "📌 <i>Salin nomor → masukkan di aplikasi &amp; minta kode → <b>OTP muncul otomatis di sini</b> (tombol hijau 🔑, ketuk untuk menyalin).</i>"
GUIDE_FULL = (
    "📖 <b>Cara mengambil OTP</b>\n\n"
    "1️⃣ Tekan <b>Get Number</b>, pilih service lalu negara.\n"
    "2️⃣ Ketuk nomor untuk menyalinnya, masukkan ke aplikasi (WhatsApp dll) dan minta kode verifikasi.\n"
    "3️⃣ <b>Tunggu di pesan nomor tadi</b> — kode OTP muncul otomatis sebagai tombol hijau 🔑 di sebelah nomor, dan bot mengirim pesan baru berisi kode. Ketuk tombolnya untuk menyalin.\n\n"
    "• Kode belum muncul? Tunggu 1–2 menit, kirim ulang kode di aplikasi, atau tekan <b>Change Number</b>.\n"
    "• Nomor ditolak aplikasi? Tekan <b>🚫 Nomor bermasalah</b> atau <b>Change Number</b>.\n"
    "• Lupa kode? Tekan <b>Cek OTP</b> di menu bawah."
)


def country_button_label(c) -> str:
    return (f"{flag(c.code)} " if config.COUNTRY_FLAGS else "") + stock_label(c)


def norm(text: str) -> str:
    return re.sub(r"[^a-z]", "", text.lower())


REPLY_KB = {
    "keyboard": [
        [btn("📱 Get Number", GREEN), btn("📁 Get File", GREEN)],
        [btn("🔍 Cek OTP", BLUE), btn("🚦 Live Traffic", BLUE)],
    ],
    "resize_keyboard": True,
    "is_persistent": True,
}

MENU = {"getnumber": "get_number", "getfile": "get_file", "cekotp": "check_otp", "livetraffic": "live_traffic", "wachecker": "wa_checker"}


WA_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # folder utama panel (wa_service.js)


def _find_node():
    """Node.js: dari PATH, lalu dari paket pip nodejs-wheel-binaries."""
    found = shutil.which("node")
    if found:
        return found
    pats = [os.path.join(WA_ROOT, ".local", "lib", "python3*", "site-packages", "nodejs_wheel", "bin", "node")]
    for pat in pats:
        hits = glob.glob(pat)
        if hits:
            return hits[0]
    return None


def start_wa_service():
    """Jalankan wa_service.js (Baileys) di background, dimatikan otomatis saat bot berhenti."""
    script = os.path.join(WA_ROOT, "wa_service.js")
    node = _find_node()
    if not node or not os.path.exists(script):
        log.warning("WA Checker nonaktif: node atau wa_service.js tidak ditemukan")
        return None
    env = dict(os.environ, NODE_OPTIONS="--max-old-space-size=768")
    logf = open(os.path.join(WA_ROOT, "wa_service.log"), "a", encoding="utf-8")
    proc = subprocess.Popen([node, script], cwd=WA_ROOT, env=env, stdout=logf, stderr=subprocess.STDOUT)
    atexit.register(lambda: proc.poll() is None and proc.terminate())
    for _ in range(40):  # sampai ~20 detik
        if proc.poll() is not None:
            break
        try:
            urllib.request.urlopen(get_checker().base + "/health", timeout=2)
            log.info("WA service siap (pid %s)", proc.pid)
            return proc
        except Exception:
            time.sleep(0.5)
    log.warning("WA service belum siap, cek wa_service.log")
    return proc


def got_none(nums):
    """Nomor di sesi yang belum menerima OTP."""
    return [n for n in nums if not n["otp"]]


class Bot:
    def __init__(self, tg: Tg, db: DB, provider: Provider, feed: GroupFeed | None = None, gate: Gate | None = None):
        self.tg, self.db, self.provider, self.feed, self.gate = tg, db, provider, feed, gate
        db.bad_ttl = config.BAD_NUMBER_HOURS * 3600
        getattr(provider, "attach_db", lambda _db: None)(db)   # provider berstok (iVAS) perlu tahu nomor yang sedang terpakai
        self.awaiting_search: dict[int, str] = {}   # user_id -> service
        self.awaiting_wa: dict[int, str] = {}       # user_id -> 'pair' atau 'check' (WA Checker)
        self.wa_last: dict[int, CheckResult] = {}   # user_id -> hasil cek WA terakhir
        self.wa_num: dict[str, tuple] = {}          # nomor (digit) -> (terdaftar?, waktu)  [mode otomatis]
        self.wa_link: dict[int, tuple] = {}         # user_id -> (tertaut?, waktu)          [mode otomatis]
        self.last_edit: dict[int, float] = {}       # session_id -> waktu edit terakhir
        self.stop = threading.Event()
        self.seen: dict[int, float] = {}             # user_id -> waktu terakhir dicatat ke tabel users
        self.bq: queue.Queue = queue.Queue(maxsize=50)   # antrean siaran ke chat pribadi
        self.bthread: threading.Thread | None = None
        self.bstart = threading.Lock()
        self._guard_checked = 0.0
        self._stock_checked = 0.0                    # waktu pengecekan stok terakhir (NEW STOCK ADD)
        self._pool = ThreadPoolExecutor(max_workers=config.WORKERS, thread_name_prefix="upd")
        self._uq: dict[int, deque] = {}
        self._uq_busy: set[int] = set()
        self._uq_lock = threading.Lock()
        self.group_nodelete: dict[int, float] = {}   # chat grup -> waktu terakhir gagal menghapus (bot bukan admin)
        self.group_notice: dict[int, float] = {}     # chat grup -> waktu info 'hanya chat pribadi' terakhir
        self.file_last: dict[int, float] = {}        # user_id -> waktu permintaan file terakhir (cooldown)
        self.file_busy: set[int] = set()             # user yang file-nya sedang dibuat
        self.file_counts: dict[tuple, int] = {}      # (user, service, negara) -> jumlah file (untuk kode 01, 02, …)
        self.file_sem = threading.Semaphore(max(1, config.FILE_MAX_PARALLEL))

    # ------------------------------------------------------- helper kirim
    def safe_edit(self, chat_id, message_id, text, markup=None):
        kw = {"reply_markup": markup} if markup else {"reply_markup": {"inline_keyboard": []}}
        for _ in range(2):
            try:
                self.tg.edit_message(chat_id, message_id, text, **kw)
                return True
            except TgError as e:
                if "not modified" in e.description:
                    return True
                if e.retry_after:
                    time.sleep(min(e.retry_after, 30))
                    continue
                log.warning("edit gagal (%s): %s", message_id, e)
                return False
        return False

    # ------------------------------------------------------------- tampilan
    def services_view(self):
        rows = [
            [btn(f"{s.name} ({s.stock})", BLUE, callback_data=f"s:{s.code}")]
            for s in self.provider.services()
        ]
        return "▪️ <b>Pilih Service</b>", {"inline_keyboard": rows}

    def countries_view(self, service: str, page: int = 0):
        """Daftar negara 2 kolom (kiri-kanan) dengan halaman Prev / n/m / Next, seperti bot PBD."""
        sname = next((s.name for s in self.provider.services() if s.code == service), service.upper())
        allc = self.visible_countries(service)
        per = config.COUNTRIES_SHOWN
        pages = max(1, -(-len(allc) // per))
        page = max(0, min(page, pages - 1))
        cells = [btn(country_button_label(c), BLUE, callback_data=f"c:{service}:{c.code}") for c in allc[page * per:(page + 1) * per]]
        cols = config.COUNTRY_COLUMNS
        rows = [cells[i:i + cols] for i in range(0, len(cells), cols)]
        if pages > 1:
            nav = []
            if page > 0:
                nav.append(btn("◀️ Prev", GREEN, callback_data=f"sp:{service}:{page - 1}"))
            nav.append(btn(f"{page + 1}/{pages}", BLUE, callback_data="noop"))
            if page < pages - 1:
                nav.append(btn("Next ▶️", GREEN, callback_data=f"sp:{service}:{page + 1}"))
            rows.append(nav)
        rows.append([btn("Cari Negara", BLUE, callback_data=f"f:{service}")])
        rows.append([btn("Kembali", RED, callback_data="bk")])
        return f"▪️ <b>Pilih Negara — {esc(sname)}</b>", {"inline_keyboard": rows}

    def search_view(self, service: str, query: str):
        q = query.strip().lower()
        found = [c for c in self.visible_countries(service) if q in c.name.lower() or q == c.code.lower()]
        rows = [
            [btn(stock_label(c), BLUE, callback_data=f"c:{service}:{c.code}")] for c in found[:8]
        ]
        rows.append([btn("Kembali", RED, callback_data=f"s:{service}")])
        title = f"▪️ <b>Hasil cari “{esc(query.strip())}”</b>" if found else f"▪️ Negara “{esc(query.strip())}” tidak ditemukan."
        return title, {"inline_keyboard": rows}

    def country_name(self, service, code):
        return next((c.name for c in self.provider.countries(service) if c.code == code), code)

    def render_session(self, s):
        nums = self.db.active_numbers(s["id"])
        got = sum(1 for n in nums if n["otp"])
        cname = self.country_name(s["service"], s["country"])
        left = max(0, int((s["expires_at"] - time.time()) // 60))
        lines = [
            f"▪️ <b>{flag(s['country'])} {esc(cname)} {len(nums)} Number:</b>",
            f"Menunggu OTP masuk... (Sesi: {config.SESSION_MINUTES:g} Menit, sisa ±{left} mnt)",
        ]
        if got:
            lines.append(f"✅ OTP masuk: {got}/{len(nums)}")
        if config.GUIDE and not got:
            lines.append(GUIDE_SHORT)
        lines.append(f"Last sync: {now_str()}")
        owner = is_owner(s["user_id"])
        auto = not owner and self.wa_auto_on(s["user_id"])
        rows = []
        for n in nums:
            st = self.wa_num_status(n["number"]) if auto else None
            if st is True:      # terdaftar di WhatsApp: biru + ikon
                label = f"{WA_ICON} {n['number']}".strip() if WA_ICON else n["number"]
                row = [btn(label, BLUE, copy_text={"text": n["number"]})]
            elif st is False:   # tidak terdaftar: merah tanpa ikon
                row = [btn(n["number"], RED, copy_text={"text": n["number"]})]
            else:
                row = [btn(n["number"], BLUE, copy_text={"text": n["number"]})]
            if n["otp"]:
                row.append(btn(f"🔑 {n['otp']}", GREEN, copy_text={"text": n["otp"]}))
            rows.append(row)
        rows.append([btn("SALIN ALL NUMBER", RED, copy_text={"text": copy_all([n["number"] for n in nums])})])
        if owner:      # owner: WA Checker manual seperti biasa
            rows.append([btn("📲 WA CHECKER", BLUE, callback_data=f"wac:sess:{s['id']}")])
        elif auto:     # user biasa yang sudah pairing
            rows.append([btn("WA CHECKER ON", BLUE, callback_data="wac:auto")])
        else:          # user biasa yang belum pairing
            rows.append([btn("📲 WA CHECKER", BLUE, callback_data="wac:pair")])
        rows.append(
            [
                btn("Change Number", RED, callback_data=f"cn:{s['id']}"),
                btn("Change Country", RED, callback_data=f"cc:{s['id']}"),
            ]
        )
        if config.REPORT_BUTTON and len(got_none(nums)) > 0:
            rows.append([btn("🚫 Nomor bermasalah", RED, callback_data=f"bn:{s['id']}")])
        if config.OTP_GROUP_URL:
            rows.append([btn(config.OTP_GROUP_LABEL, GREEN, url=config.OTP_GROUP_URL)])
        return "\n".join(lines), {"inline_keyboard": rows}

    def render_ended(self, s, nums, reason: str):
        cname = self.country_name(s["service"], s["country"])
        lines = [f"▪️ <b>{flag(s['country'])} {esc(cname)}</b> — {esc(reason)}"]
        for n in nums:
            lines.append(esc(n["number"]) + (f"  →  <code>{esc(n['otp'])}</code>" if n["otp"] else ""))
        return "\n".join(lines)

    # -------------------------------------------------------------- sesi
    def end_session(self, s, status, reason, edit=True):
        nums = self.db.active_numbers(s["id"])
        if edit and s["message_id"]:
            self.safe_edit(s["chat_id"], s["message_id"], self.render_ended(s, nums, reason))
        self.db.close_session(s["id"], status)
        self.last_edit.pop(s["id"], None)
        try:
            self.provider.release([n["ref"] for n in nums if not n["otp"]])
        except Exception as e:
            log.warning("release gagal: %s", e)

    def start_session(self, user_id, chat_id, service, country, reuse_message_id=None):
        old = self.db.active_session_of(user_id)
        if old:
            same_msg = reuse_message_id is not None and old["message_id"] == reuse_message_id
            self.end_session(old, "closed", "sesi diganti", edit=not same_msg)
        if self.is_hidden(service, country):
            return self._reply(chat_id, reuse_message_id, "⚠️ Negara ini sedang dinonaktifkan sementara karena OTP-nya jarang masuk. Pilih negara lain.")
        try:
            got = self.provider.acquire(service, country, config.NUMBERS_PER_REQUEST)
        except ProviderError as e:
            return self._reply(chat_id, reuse_message_id, f"⚠️ {esc(e)}")
        except Exception:
            log.exception("acquire gagal")
            return self._reply(chat_id, reuse_message_id, "⚠️ Provider sedang bermasalah, coba lagi sebentar.")
        if not got:
            return self._reply(chat_id, reuse_message_id, "⚠️ Stok nomor habis untuk negara ini.")
        sid = self.db.create_session(user_id, chat_id, service, country, config.SESSION_MINUTES)
        self.db.add_numbers(sid, [(n.number, n.ref) for n in got])
        if not is_owner(user_id) and self.wa_auto_on(user_id):   # WA Checker otomatis (gaya ZTEX)
            if reuse_message_id:
                self.safe_edit(chat_id, reuse_message_id, WA_AUTO_CHECKING_TEXT)
            else:
                try:
                    reuse_message_id = self.tg.send_message(chat_id, WA_AUTO_CHECKING_TEXT)["message_id"]
                except Exception:
                    reuse_message_id = None
            self.wa_check_numbers(user_id, [n.number for n in got])
        s = self.db.get_session(sid)
        text, markup = self.render_session(s)
        if reuse_message_id:
            self.safe_edit(chat_id, reuse_message_id, text, markup)
            mid = reuse_message_id
        else:
            mid = self.tg.send_message(chat_id, text, reply_markup=markup)["message_id"]
        self.db.set_message(sid, mid)
        self.last_edit[sid] = time.time()

    def _reply(self, chat_id, message_id, text):
        if message_id:
            self.safe_edit(chat_id, message_id, text)
        else:
            self.tg.send_message(chat_id, text)

    def cmd_cekjoin(self, chat_id, user):
        if not self.gate:
            return self.tg.send_message(
                chat_id,
                "❌ <b>Force join NONAKTIF.</b>\n<code>FORCE_JOIN</code> kosong / file <code>.env</code> yang terbaca belum berisi pengaturannya.",
            )
        lines = ["🔎 <b>Force join AKTIF</b>", f"Akun Anda (ID <code>{user['id']}</code>):"] + [esc(x) for x in self.gate.diagnose(user["id"])]
        lines.append("\nJika semua ✅, bot memang langsung membuka menu. Tes dengan akun yang BELUM join.")
        self.tg.send_message(chat_id, "\n".join(lines))

    # --------------------------------------------------------- menu utama
    def cmd_start(self, chat_id, user):
        name = esc(user.get("first_name", ""))
        self.tg.send_message(
            chat_id,
            f"Halo <b>{name}</b> 👋\nTekan <b>Get Number</b> untuk mengambil nomor, lalu tunggu OTP masuk."
            + ("\n\n" + GUIDE_FULL if config.GUIDE else ""),
            reply_markup=REPLY_KB,
        )

    def get_number(self, chat_id, user):
        text, markup = self.services_view()
        self.tg.send_message(chat_id, text, reply_markup=markup)

    # ------------------------------------------------------- Get File (paket)
    def top_packages(self, n):
        """Kombinasi service+negara dengan stok/hits terbesar."""
        combos = []
        for sv in self.provider.services():
            if config.FILE_SERVICES and sv.code not in config.FILE_SERVICES:
                continue
            for c in self.visible_countries(sv.code):
                if len(f"fp:{sv.code}:{c.code}".encode()) <= 64:  # batas callback_data Telegram
                    combos.append((c.stock, sv, c))
        combos.sort(key=lambda t: -t[0])
        return combos[:n]

    def packages_view(self, user_id):
        pk = self.top_packages(config.FILE_PACKAGES)
        if not pk:
            return "Belum ada paket nomor yang tersedia saat ini.", {"inline_keyboard": [[btn("Back Menu", callback_data="bm")]]}
        rows = []
        for _stock, sv, c in pk:
            idx = self.file_counts.get((user_id, sv.code, c.code), 0) + 1
            rows.append((sv, c, idx))
        w1 = max([7] + [len(sv.name) for sv, _c, _i in rows])
        w2 = max([6] + [len(f"{c.name} {i:02d}") for _sv, c, i in rows])
        table = [f"{'LAYANAN':<{w1}}  {'NEGARA':<{w2}}  KODE"]
        table += [f"{sv.name:<{w1}}  {c.name + f' {i:02d}':<{w2}}  {c.code}-{i:02d}" for sv, c, i in rows]
        text = (
            "📥 <b>DOWNLOAD FILE NOMOR</b>\n<pre>" + esc("\n".join(table)) + "</pre>\n"
            f"Tiap file berisi ±{config.FILE_NUMBERS_PER_FILE} nomor. Pilih paket di bawah."
        )
        buttons = [btn(f"{flag(c.code)} {c.name} {i:02d} [{sv.name}]", BLUE, callback_data=f"fp:{sv.code}:{c.code}") for sv, c, i in rows]
        kb = [buttons[k:k + 2] for k in range(0, len(buttons), 2)]
        kb.append([btn("📜 Riwayat 24 jam", callback_data="fh")])
        kb.append([btn("Back Menu", callback_data="bm")])
        return text, {"inline_keyboard": kb}

    def get_file(self, chat_id, user):
        text, markup = self.packages_view(user["id"])
        self.tg.send_message(chat_id, text, reply_markup=markup)

    def send_history(self, chat_id, user):
        rows = self.db.numbers_of_user(user["id"], time.time() - 24 * 3600)
        if not rows:
            return self.tg.send_message(chat_id, "Belum ada nomor dalam 24 jam terakhir.")
        lines = ["service | negara | nomor | otp"]
        for r in rows:
            lines.append(f"{r['service']} | {r['country']} | {r['number']} | {r['otp'] or '-'}")
        self.tg.send_document(
            chat_id, f"riwayat_{datetime.now(config.TIMEZONE):%Y%m%d_%H%M%S}.txt",
            "\n".join(lines).encode(), caption=f"{len(rows)} nomor (24 jam terakhir)",
        )

    def start_file(self, cq, chat_id, user, service, country):
        uid, now = user["id"], time.time()
        if uid in self.file_busy:
            return self.tg.answer_callback(cq["id"], "File sebelumnya masih diproses, tunggu sebentar.", True)
        wait = config.FILE_COOLDOWN - (now - self.file_last.get(uid, 0))
        if wait > 0:
            return self.tg.answer_callback(cq["id"], f"Tunggu {int(wait) + 1} detik sebelum minta file lagi.", True)
        self.file_last[uid] = now
        self.file_busy.add(uid)
        self.tg.answer_callback(cq["id"], f"⏳ Mengambil {config.FILE_NUMBERS_PER_FILE} nomor…")
        # di thread terpisah: mengambil N nomor = N panggilan API, tidak boleh memblokir pengguna lain
        threading.Thread(target=self._make_file, args=(chat_id, user, service, country), daemon=True, name="makefile").start()

    def _make_file(self, chat_id, user, service, country):
        uid, want = user["id"], config.FILE_NUMBERS_PER_FILE
        notice = None
        try:
            with self.file_sem:
                sname = next((x.name for x in self.provider.services() if x.code == service), service.upper())
                cname = self.country_name(service, country)
                idx = self.file_counts.get((uid, service, country), 0) + 1
                label = f"{cname} {idx:02d} [{sname}]"
                notice = self.tg.send_message(chat_id, f"⏳ Menyiapkan file <b>{esc(label)}</b> ({want} nomor)…")["message_id"]
                if self.is_hidden(service, country):
                    self.file_last.pop(uid, None)
                    return self.safe_edit(chat_id, notice, "⚠️ Paket ini sedang dinonaktifkan sementara karena OTP-nya jarang masuk. Pilih paket lain.")
                try:
                    got = self.provider.acquire(service, country, want)
                except ProviderError as e:
                    self.file_last.pop(uid, None)  # gagal total: jangan hitung cooldown
                    return self.safe_edit(chat_id, notice, f"⚠️ {esc(e)}")
                if not got:
                    self.file_last.pop(uid, None)
                    return self.safe_edit(chat_id, notice, "⚠️ Stok nomor habis untuk paket ini.")
                sid = self.db.create_session(uid, chat_id, service, country, config.SESSION_MINUTES, kind="file")
                self.db.add_numbers(sid, [(n.number, n.ref) for n in got])
                self.file_counts[(uid, service, country)] = idx
                base = re.sub(r"[^A-Za-z0-9]+", "_", f"{cname} {sname} {country}-{idx:02d}").strip("_")
                caption = (
                    f"📥 {flag(country)} {cname} {idx:02d} [{sname}]\n{len(got)} nomor"
                    + (f" (diminta {want})" if len(got) < want else "")
                    + f" • sesi {config.SESSION_MINUTES:g} menit.\nOTP yang masuk dikirim ke grup OTP dan bisa dicek lewat Cek OTP."
                )
                self.tg.send_document(chat_id, f"{base}_{len(got)}nomor.txt", ("\n".join(n.number for n in got) + "\n").encode(), caption=caption)
                self.safe_edit(chat_id, notice, f"✅ File <b>{esc(label)}</b> siap ({len(got)} nomor).")
        except Exception:
            log.exception("gagal membuat file")
            self.file_last.pop(uid, None)
            try:
                (self.safe_edit(chat_id, notice, "⚠️ Gagal membuat file, coba lagi sebentar.") if notice
                 else self.tg.send_message(chat_id, "⚠️ Gagal membuat file, coba lagi sebentar."))
            except Exception:
                pass
        finally:
            self.file_busy.discard(uid)

    def check_otp(self, chat_id, user):
        sessions = self.db.active_sessions_of(user["id"])
        if sessions:
            try:  # satu kali poll untuk semua sesi user (live + file)
                refs = [n["ref"] for s in sessions for n in self.db.active_numbers(s["id"])]
                found = self.provider.poll(refs) if refs else {}
                for s in sessions:
                    self._apply_otps(s, found)
            except Exception:
                log.exception("sync gagal")
            nums = [n for s in sessions for n in self.db.active_numbers(s["id"])]
        else:
            nums = [r for r in self.db.numbers_of_user(user["id"], time.time() - 24 * 3600)][-5:]
        got = [n for n in nums if n["otp"]]
        if not got:
            return self.tg.send_message(chat_id, "Belum ada OTP masuk. Tunggu sebentar lalu cek lagi.")
        shown = got[-30:]
        lines = ["🔑 <b>OTP masuk:</b>"] + [f"{esc(n['number'])}  →  <code>{esc(n['otp'])}</code>" for n in shown]
        if len(got) > len(shown):
            lines.append(f"… dan {len(got) - len(shown)} lainnya (lihat Get File → Riwayat)")
        self.tg.send_message(chat_id, "\n".join(lines))

    # ------------------------------------------------------- Live Traffic
    def hour_start(self, ts: float | None = None) -> float:
        dt = datetime.fromtimestamp(ts, config.TIMEZONE) if ts is not None else datetime.now(config.TIMEZONE)
        return dt.replace(minute=0, second=0, microsecond=0).timestamp()

    def day_start(self, ts: float | None = None) -> float:
        dt = datetime.fromtimestamp(ts, config.TIMEZONE) if ts is not None else datetime.now(config.TIMEZONE)
        return dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()

    def traffic_counts(self, start: float | None = None, end: float | None = None) -> list[tuple[str, str, int]]:
        """[(kode_negara, nama, jumlah)] pada [start, end), terbanyak dulu.
        Tanpa argumen = sejak awal jam ini (mode hourly) atau sejak 00:00 hari ini (mode daily)."""
        if start is None:
            start = self.day_start() if config.TRAFFIC_RESET == "daily" else self.hour_start()
        counts = {}
        if config.TRAFFIC_SOURCE == "network":
            for r in self.provider.live_feed(500) or []:
                if r["time"] >= start and (end is None or r["time"] < end):
                    key = r["country_iso"] or r["country"]
                    counts[key] = counts.get(key, 0) + 1
        else:
            counts = {r["country"]: r["n"] for r in self.db.traffic_since(start, end)}
        rows = [(k, country_label(k), n) for k, n in counts.items()]
        rows.sort(key=lambda t: (-t[2], t[1]))
        return rows

    def traffic_text(self, rows, span: tuple[float, float] | None = None) -> str:
        total = sum(n for _c, _nm, n in rows)
        lines = ["📶 <b>LIVE TRAFFIC</b> 🔥"]
        daily = config.TRAFFIC_RESET == "daily"
        if span:
            a, b = (datetime.fromtimestamp(t, config.TIMEZONE) for t in span)
            end = "24:00" if (b.hour, b.minute) == (0, 0) and b > a else f"{b:%H:%M}"
            lines.append(f"🕐 {a:%H:%M} – {end}" + (f" • {a:%d/%m/%Y}" if daily else ""))
        elif daily:
            lines.append(f"🕐 00:00 – sekarang • {datetime.now(config.TIMEZONE):%d/%m/%Y}")
        lines.append("")
        if not rows:
            lines.append("Belum ada OTP masuk hari ini." if daily else "Belum ada OTP masuk jam ini.")
        for i, (code, name, n) in enumerate(rows[:10], 1):
            lines.append(f"{i}. {flag(code)} {esc(name)} — {n} SMS ({n / total * 100:.1f}%)")
        lines += ["", "<i>(Traffic direset otomatis setiap jam 00:00)</i>" if daily else "<i>(Traffic direset otomatis setiap jam)</i>"]
        return "\n".join(lines)

    # ------------------------------------------------- penjaga kualitas negara
    def _guard_state(self) -> dict:
        try:
            return json.loads(self.db.get_meta("guard_state", "{}") or "{}")
        except ValueError:
            return {}

    def is_hidden(self, service: str, country: str) -> bool:
        if not config.GUARD:
            return False
        return self._guard_state().get(f"{service}|{country}", {}).get("until", 0) > time.time()

    def visible_countries(self, service: str):
        cs = self.provider.countries(service)
        return [c for c in cs if not self.is_hidden(service, c.code)] if config.GUARD else cs

    def guard_eval(self):
        """Sembunyikan (service, negara) bila cukup banyak sesi selesai dan hampir tidak ada yang menerima OTP.
        Setelah GUARD_HIDE_MINUTES dicoba lagi; penilaian ulang hanya memakai sesi sesudah masa sembunyi."""
        if not config.GUARD:
            return
        now = time.time()
        start = now - config.GUARD_WINDOW_HOURS * 3600
        state, hidden_now = self._guard_state(), []
        for svc, cc in self.db.ended_live_combos(start):
            key = f"{svc}|{cc}"
            st = state.get(key, {})
            if st.get("until", 0) > now:
                continue
            total, ok = self.db.session_outcome(svc, cc, max(start, st.get("until", 0)))
            if total >= config.GUARD_MIN_SESSIONS and ok / total < config.GUARD_MIN_RATE:
                state[key] = {"until": now + config.GUARD_HIDE_MINUTES * 60, "total": total, "ok": ok}
                hidden_now.append((svc, cc, total, ok))
        if hidden_now:
            self.db.set_meta("guard_state", json.dumps(state))
            for svc, cc, total, ok in hidden_now:
                self.notify_admins(
                    f"⚠️ <b>{esc(svc.upper())} • {esc(country_label(cc))}</b> disembunyikan {config.GUARD_HIDE_MINUTES:g} menit: "
                    f"hanya {ok} dari {total} sesi yang menerima OTP ({ok / total:.0%}). Dicoba lagi otomatis setelah itu."
                )

    def notify_admins(self, text: str):
        for aid in config.ADMIN_IDS:
            try:
                self.tg.send_message(aid, text)
            except Exception as e:
                log.warning("gagal memberi tahu admin %s: %s", aid, e)

    def cmd_diag(self, chat_id):
        """Diagnosa untuk admin: kesehatan jalur provider, jumlah sesi/OTP, antrean grup."""
        live, files, waiting, h1, h24 = self.db.diag_counts()
        now = datetime.now(config.TIMEZONE)
        lines = [
            "🩺 <b>DIAGNOSA</b>",
            f"Waktu server: {now:%H:%M:%S} ({config.TIMEZONE}) • UTC {datetime.utcnow():%H:%M:%S}",
            f"Sesi aktif: {live} Get Number, {files} Get File • nomor menunggu OTP: {waiting}",
            f"OTP masuk ke bot: {h1} (1 jam), {h24} (24 jam)",
        ]
        if self.feed is not None and hasattr(self.feed, "q"):
            lines.append(f"Antrean grup: {self.feed.q.qsize()} menunggu")
        try:
            lines += [esc(x) for x in self.provider.diag()] or ["(provider ini tidak punya data diagnosa)"]
        except Exception as e:
            lines.append(f"diagnosa provider gagal: {esc(e)}")
        lines.append(f"Nomor dilaporkan bermasalah: {self.db.bad_count(time.time() - 86400)} (24 jam), dihindari {config.BAD_NUMBER_HOURS:g} jam")
        hidden = [k for k, v in self._guard_state().items() if v.get("until", 0) > time.time()] if config.GUARD else []
        lines.append(f"Negara disembunyikan penjaga: {len(hidden)}")
        lines.append(
            "\n<i>Cara membaca: kalau “SMS terbaru di akun” sudah lama padahal pengguna meminta kode, SMS tidak sampai ke akun "
            "provider (masalah di layanan/nomor, bukan bot). Kalau SMS terbaru baru tapi OTP tidak muncul, kirim hasil ini ke pengembang.</i>"
        )
        self.tg.send_message(chat_id, "\n".join(lines))

    def cmd_guard(self, chat_id, text):
        """/guard = status; /guard buka <ISO> = buka negara yang disembunyikan (semua layanan)."""
        parts = text.split()
        state, now = self._guard_state(), time.time()
        if len(parts) >= 3 and parts[1].lower() == "buka":
            iso, n = parts[2].upper(), 0
            for k, v in state.items():
                if k.split("|", 1)[1] == iso and v.get("until", 0) > now:
                    v["until"] = now
                    n += 1
            self.db.set_meta("guard_state", json.dumps(state))
            return self.tg.send_message(chat_id, f"✅ {iso} dibuka lagi ({n} entri). Penilaian ulang mulai dari sesi baru.")
        rows = [f"• {esc(k.split('|')[0].upper())} {esc(country_label(k.split('|')[1]))} — {v['ok']}/{v['total']} sesi dapat OTP, "
                f"buka lagi {int((v['until'] - now) / 60) + 1} mnt" for k, v in state.items() if v.get("until", 0) > now]
        head = (f"🛡 <b>Penjaga negara</b> {'AKTIF' if config.GUARD else 'MATI'} — sembunyikan bila &lt;{config.GUARD_MIN_RATE:.0%} "
                f"dari ≥{config.GUARD_MIN_SESSIONS} sesi ({config.GUARD_WINDOW_HOURS:g} jam terakhir).")
        self.tg.send_message(chat_id, head + "\n" + ("\n".join(rows) if rows else "Tidak ada negara yang disembunyikan.")
                             + "\n\nBuka manual: <code>/guard buka ID</code>")

    @staticmethod
    def fmt_count(n: int) -> str:
        return f"{n / 1000:.1f}K" if n >= 1000 else str(n)

    def stock_post(self, service: str, sname: str, iso: str, added: int, private: bool = False) -> tuple[str, dict | None]:
        """Teks + tombol pengumuman stok baru, gaya ZTEX. private=True: tombol membuka daftar negara layanan itu
        langsung di chat bot (di grup/channel tombolnya link ke bot)."""
        text = (
            "<b>NEW STOCK ADD</b> 💥\n"
            f"{flag(iso)} | 📱 <b>{esc(sname)} {self.fmt_count(added)} NUM</b>\n"
            f"💲 | RATE PER OTP {esc(config.STOCK_RATE_TEXT)}"
        )
        if private:
            return text, {"inline_keyboard": [[{"text": f"Getnumber {sname}", "callback_data": f"s:{service}", "style": "success"}]]}
        url = getattr(self.feed, "bot_url", "")
        markup = {"inline_keyboard": [[{"text": f"Getnumber {sname}", "url": url, "style": "success"}]]} if url else None
        return text, markup

    def post_stock_if_changed(self):
        """Umumkan negara/stok baru ke grup OTP & channel. Membandingkan total nomor di akun dengan catatan terakhir
        (disimpan di DB). Pengecekan pertama hanya mencatat (tanpa pengumuman) supaya instalasi tidak membanjiri grup."""
        if not (config.STOCK_ANNOUNCE and self.feed):
            return
        now = time.time()
        if now - self._stock_checked < config.STOCK_CHECK_INTERVAL:
            return
        self._stock_checked = now
        cur = self.provider.pool_stock()
        raw = self.db.get_meta("stock_snapshot")
        if raw is None and not cur:
            return                      # provider belum memuat data; jangan jadikan 'kosong' sebagai acuan
        snap = json.loads(raw) if raw else None
        self.db.set_meta("stock_snapshot", json.dumps({f"{sv}|{iso}": n for (sv, iso), (_nm, n) in cur.items()}))
        if snap is None:
            return
        news = []
        for (sv, iso), (name, total) in cur.items():
            added = total - snap.get(f"{sv}|{iso}", 0)
            if added >= config.STOCK_ANNOUNCE_MIN:
                news.append((added, sv, name, iso))
        chats = config.STOCK_ANNOUNCE_IDS or None
        for added, sv, name, iso in sorted(news, reverse=True)[:10]:
            text, markup = self.stock_post(sv, name, iso, added)
            self.feed.post_text(text, markup, chats)
            if config.STOCK_ANNOUNCE_USERS:
                self.broadcast(*self.stock_post(sv, name, iso, added, private=True))

    # ---------------------------------------------------- siaran ke pengguna
    def touch(self, user_id, chat_id):
        """Catat pengguna yang pernah memakai bot (untuk siaran). Ditulis maks 1x per 5 menit per pengguna."""
        now = time.time()
        if now - self.seen.get(user_id, 0) < 300:
            return
        self.seen[user_id] = now
        self.db.touch_user(user_id, chat_id)

    def broadcast(self, text: str, markup: dict | None = None):
        """Antrekan pesan ke semua pengguna (dikirim di thread sendiri dengan batas laju; tidak memblokir bot)."""
        with self.bstart:
            if not self.bthread:
                self.bthread = threading.Thread(target=self._broadcast_loop, daemon=True, name="broadcast")
                self.bthread.start()
        try:
            self.bq.put_nowait((text, markup))
        except queue.Full:
            log.warning("antrean siaran penuh, pesan dilewati")

    def _broadcast_loop(self):
        while not self.stop.is_set():
            try:
                text, markup = self.bq.get(timeout=1)
            except queue.Empty:
                continue
            try:
                self._broadcast_send(text, markup)
            except Exception:
                log.exception("siaran gagal")

    def _broadcast_send(self, text: str, markup: dict | None):
        ok = bad = 0
        for chat_id in self.db.broadcast_users():
            if config.ALLOWED_USER_IDS and chat_id not in config.ALLOWED_USER_IDS:
                continue
            for attempt in range(2):
                try:
                    self.tg.send_message(chat_id, text, **({"reply_markup": markup} if markup else {}))
                    ok += 1
                    break
                except TgError as e:
                    if e.retry_after and attempt == 0:
                        time.sleep(min(e.retry_after, 30))
                        continue
                    if e.code in (400, 403):      # memblokir bot / akun dihapus / chat tidak ada
                        self.db.mark_blocked(chat_id)
                    bad += 1
                    break
            time.sleep(config.BROADCAST_INTERVAL)
        log.info("siaran selesai: %d terkirim, %d gagal", ok, bad)

    def post_traffic_if_due(self):
        """Tiap jam (menit ke-TRAFFIC_POST_MINUTE) posting ringkasan jam yang baru selesai ke grup OTP.
        Penanda disimpan di DB agar restart bot tidak menghasilkan postingan ganda."""
        if not (config.TRAFFIC_HOURLY and (self.feed or config.TRAFFIC_HOURLY_USERS)):
            return
        cur = self.hour_start()
        if time.time() < cur + config.TRAFFIC_POST_MINUTE * 60:
            return
        if datetime.fromtimestamp(cur, config.TIMEZONE).hour % config.TRAFFIC_EVERY_HOURS:
            return                       # bukan jam giliran posting (mis. tiap 2 jam → hanya jam genap)
        if float(self.db.get_meta("traffic_posted", 0)) >= cur:
            return
        self.db.set_meta("traffic_posted", cur)
        if config.TRAFFIC_RESET == "daily":
            # akumulasi hari itu sampai jam ini; pukul 00.xx = rekap penuh hari kemarin
            prev = self.day_start(cur - 1) if self.day_start(cur) == cur else self.day_start(cur)
        else:
            prev = cur                       # mode hourly: rangkuman TRAFFIC_EVERY_HOURS jam terakhir
            for _ in range(config.TRAFFIC_EVERY_HOURS):
                prev = self.hour_start(prev - 1)   # mundur satu jam (aman terhadap pergantian DST)
        rows = self.traffic_counts(prev, cur)
        if rows:  # jam sepi tidak diposting
            text = self.traffic_text(rows, (prev, cur))
            if self.feed:
                self.feed.post_text(text, None, config.TRAFFIC_POST_IDS or None)
            if config.TRAFFIC_HOURLY_USERS:
                self.broadcast(text)

    def live_traffic(self, chat_id, user):
        self.tg.send_message(chat_id, self.traffic_text(self.traffic_counts()))

    # ----------------------------------------------------------- callback
    # ----------------------------------------------------------- WA Checker
    def wa_status(self, user_id):
        """(sudah tertaut?, nomor WhatsApp) milik user ini."""
        try:
            st = get_checker().status(user_id)
        except WaError:
            return False, None
        return st.get("status") in ("connected", "idle", "connecting"), st.get("phone")

    # --- mode otomatis gaya ZTEX (user biasa, bukan owner)
    def wa_auto_on(self, user_id) -> bool:
        """True kalau WhatsApp user sudah tertaut (disimpan 60 detik supaya tidak cek terus)."""
        hit = self.wa_link.get(user_id)
        if hit and time.time() - hit[1] < WA_LINK_TTL:
            return hit[0]
        linked, _ = self.wa_status(user_id)
        self.wa_link[user_id] = (linked, time.time())
        return linked

    @staticmethod
    def _wa_key(number) -> str:
        return normalize_number(str(number)) or re.sub(r"\D", "", str(number))

    def wa_num_status(self, number):
        hit = self.wa_num.get(self._wa_key(number))
        if hit and time.time() - hit[1] < WA_NUM_TTL:
            return hit[0]
        return None

    def wa_check_numbers(self, user_id, numbers) -> None:
        """Cek nomor ke wa_service lalu simpan hasilnya. Tidak pernah error; kalau gagal nomor tampil tanpa warna."""
        todo = [k for k in dict.fromkeys(self._wa_key(n) for n in numbers) if k and self.wa_num_status(k) is None]
        if not todo:
            return
        try:
            data = get_checker()._call("POST", "/check", {"user": str(user_id), "phones": todo},
                                       timeout=WA_AUTO_TIMEOUT)
            now = time.time()
            for r in data.get("results", []):
                self.wa_num[str(r["phone"])] = (bool(r["exists"]), now)
        except WaError as e:
            log.info("WA auto-check dilewati (%s): %s", user_id, e)
            if e.code in ("not_linked", "logged_out"):
                self.wa_link[user_id] = (False, time.time())
        except Exception:
            log.exception("WA auto-check gagal")
        if len(self.wa_num) > 20000:   # bersihkan yang kedaluwarsa
            cut = time.time() - WA_NUM_TTL
            self.wa_num = {k: v for k, v in self.wa_num.items() if v[1] > cut}

    def wa_refresh_session(self, user_id):
        """Setelah pairing: langsung warnai nomor di sesi aktif user."""
        s = self.db.active_session_of(user_id)
        if not s or not s["message_id"]:
            return
        self.wa_check_numbers(user_id, [n["number"] for n in self.db.active_numbers(s["id"])])
        text, markup = self.render_session(self.db.get_session(s["id"]))
        self.safe_edit(s["chat_id"], s["message_id"], text, markup)
        self.last_edit[s["id"]] = time.time()

    def wa_checker(self, chat_id, user):
        """Tombol 📲 WA Checker: menu kalau sudah tertaut, pairing kalau belum."""
        self.awaiting_wa.pop(user["id"], None)
        threading.Thread(target=self._wa_menu_job, args=(chat_id, user["id"]), daemon=True).start()

    def _wa_menu_job(self, chat_id, uid):
        try:
            linked, phone = self.wa_status(uid)
            self.wa_link[uid] = (linked, time.time())
            if linked and is_owner(uid):   # owner: cek manual (kirim daftar nomor, maks 500)
                self.awaiting_wa[uid] = "check"
                self.tg.send_message(chat_id, checker_menu_text(phone), reply_markup=CHECKER_MENU_KEYBOARD)
            elif linked:                   # user biasa: mode otomatis, tidak ada cek manual
                self.tg.send_message(chat_id, wa_auto_menu_text(phone), reply_markup=WA_AUTO_MENU_KEYBOARD)
            else:
                self.wa_ask_pairing(chat_id, uid)
        except Exception:
            log.exception("WA Checker menu gagal")
            self.tg.send_message(chat_id, "⚠️ WA Checker belum bisa dibuka, coba lagi.")

    def wa_ask_pairing(self, chat_id, user_id):
        self.awaiting_wa[user_id] = "pair"
        self.tg.send_message(chat_id, PAIRING_PROMPT, reply_markup=PAIRING_KEYBOARD)

    def wa_pair_run(self, chat_id, user_id, text):
        threading.Thread(target=self._wa_pair_job, args=(chat_id, user_id, text), daemon=True).start()

    def _wa_pair_job(self, chat_id, user_id, text):
        phone = normalize_number(text)
        if not phone:
            self.awaiting_wa[user_id] = "pair"
            return self.tg.send_message(chat_id, "⚠️ Nomor tidak valid. Contoh: <code>6281234567890</code>")
        try:
            code = get_checker().pair(user_id, phone)
            self.tg.send_message(chat_id, pairing_code_text(code, phone), reply_markup=PAIRING_CODE_KEYBOARD)
            ok = asyncio.run(get_checker().wait_connected(user_id))
            self.awaiting_wa.pop(user_id, None)
            if ok:
                _, linked_phone = self.wa_status(user_id)
                self.wa_link[user_id] = (True, time.time())
                if is_owner(user_id):
                    self.tg.send_message(chat_id, connected_text(linked_phone or phone))
                else:
                    self.tg.send_message(chat_id, WA_AUTO_ACTIVE_TEXT)
                    try:
                        self.wa_refresh_session(user_id)
                    except Exception:
                        log.exception("gagal mewarnai sesi setelah pairing")
            else:
                self.tg.send_message(chat_id, PAIRING_FAILED_TEXT, reply_markup=PAIRING_KEYBOARD)
        except WaError as e:
            self.awaiting_wa[user_id] = "pair"
            self.tg.send_message(chat_id, f"⚠️ {esc(e)}")
        except Exception:
            log.exception("WA pairing error")
            self.awaiting_wa.pop(user_id, None)
            self.tg.send_message(chat_id, "⚠️ Pairing gagal, coba lagi nanti.")

    def wa_run(self, chat_id, user_id, text):
        threading.Thread(target=self._wa_job, args=(chat_id, user_id, text), daemon=True).start()

    def _wa_job(self, chat_id, user_id, text):
        valid, invalid, _ = parse_numbers(text)
        if not valid:
            return self.tg.send_message(chat_id, "⚠️ Tidak ada nomor valid yang terbaca.\nContoh: <code>6281234567890</code>")
        if len(valid) > MAX_NUMBERS:
            return self.tg.send_message(chat_id, f"⚠️ Ada {len(valid)} nomor, maksimal {MAX_NUMBERS}. Bagi jadi beberapa kali cek ya.")
        notice = self.tg.send_message(chat_id, f"⏳ Mengecek {len(valid)} nomor…\n{bar(0, len(valid))} 0%")
        mid = (notice or {}).get("message_id")

        def progress(done, total):
            if mid:
                try:
                    self.tg.edit_message(chat_id, mid, f"⏳ Mengecek {total} nomor…\n{bar(done, total)} {pct(done, total)}")
                except Exception:
                    pass
        try:
            res = asyncio.run(get_checker().check(user_id, text, progress))
        except Exception as e:
            log.exception("WA Checker error")
            return self.tg.send_message(chat_id, f"⚠️ WA Checker gagal: {esc(e)}")
        finally:
            if mid:
                try:
                    self.tg.call("deleteMessage", chat_id=chat_id, message_id=mid)
                except Exception:
                    pass
        self.wa_last[user_id] = res
        if res.needs_pairing:
            self.wa_ask_pairing(chat_id, user_id)
            return
        report, _ = format_report(res)
        self.tg.send_message(chat_id, report, reply_markup=result_markup(res))

    def wa_from_session(self, chat_id, user_id, sid):
        s = self.db.get_session(int(sid)) if str(sid).isdigit() else None
        if not s or s["user_id"] != user_id:
            return self.tg.send_message(chat_id, "⚠️ Sesi tidak ditemukan.")
        nums = [n["number"] for n in self.db.active_numbers(s["id"])]
        if not nums:
            return self.tg.send_message(chat_id, "⚠️ Belum ada nomor di sesi ini.")
        self.wa_run(chat_id, user_id, "\n".join(nums))

    def wa_send_file(self, chat_id, res, only_registered):
        stamp = time.strftime("%Y%m%d_%H%M")
        if only_registered:
            nums = res.registered
            content = ("\n".join(nums) + "\n").encode()
            caption = f"✅ {len(nums)} nomor terdaftar"
            name = f"wa_terdaftar_{stamp}.txt"
        else:
            content, caption, name = build_file(res), "📄 Hasil lengkap WA Checker", f"hasil_wa_checker_{stamp}.txt"
        self.tg.send_document(chat_id, name, content, caption=caption)

    def wa_callback(self, cq):
        user = cq["from"]
        uid = user["id"]
        msg = cq.get("message") or {}
        chat_id = msg.get("chat", {}).get("id")
        _, _, rest = cq.get("data", "").partition(":")
        action, _, arg = rest.partition(":")
        self.tg.answer_callback(cq["id"])
        try:
            if action == "cancel":
                self.awaiting_wa.pop(uid, None)
                self.tg.send_message(chat_id, "❌ Dibatalkan.")
            elif action == "repair":
                self.wa_ask_pairing(chat_id, uid)
            elif action == "logout":
                threading.Thread(target=self._wa_logout_job, args=(chat_id, uid), daemon=True).start()
            elif action == "new":
                self.wa_checker(chat_id, user)
            elif action == "sess":
                if is_owner(uid):
                    self.wa_from_session(chat_id, uid, arg)
                else:               # tombol lama di pesan sebelum update: arahkan ke mode otomatis
                    self.wa_checker(chat_id, user)
            elif action in ("auto", "pair"):   # WA CHECKER ON / WA CHECKER (belum pairing)
                self.wa_checker(chat_id, user)
            elif action in ("file", "ok", "retry"):
                res = self.wa_last.get(uid)
                if not res:
                    return self.tg.send_message(chat_id, "⚠️ Hasil sudah kedaluwarsa, silakan cek ulang.")
                if action == "file":
                    self.wa_send_file(chat_id, res, False)
                elif action == "ok":
                    self.wa_send_file(chat_id, res, True)
                elif res.failed:
                    self.wa_run(chat_id, uid, "\n".join(res.failed))
        except Exception:
            log.exception("WA callback gagal: %s", cq.get("data"))

    def _wa_logout_job(self, chat_id, uid):
        try:
            get_checker().logout(uid)
            self.awaiting_wa.pop(uid, None)
            self.wa_last.pop(uid, None)
            self.wa_link[uid] = (False, time.time())
            self.tg.send_message(chat_id, LOGOUT_TEXT)
        except WaError as e:
            log.warning("logout WA gagal: %s", e)
            self.tg.send_message(chat_id, f"⚠️ Logout gagal: {esc(e)}")

    def on_callback(self, cq):
        user, data = cq["from"], cq.get("data", "")
        msg = cq.get("message") or {}
        chat_id, mid = msg.get("chat", {}).get("id"), msg.get("message_id")
        if not chat_id:
            return self.tg.answer_callback(cq["id"])
        if msg.get("chat", {}).get("type", "private") != "private":
            return self.tg.answer_callback(cq["id"], "Gunakan bot lewat chat pribadi.", True)
        kind, _, rest = data.partition(":")
        if kind in ("s", "sp", "bk", "f", "noop", "bm"):  # tombol ringan: hentikan animasi loading di HP segera
            self.tg.answer_callback(cq["id"])
        if kind == "jn":  # tombol Refresh
            return self.on_refresh(cq, chat_id, mid, user)
        if self.gate and self.gate.missing(user["id"]):
            self.tg.answer_callback(cq["id"], "Join dulu grup yang diwajibkan, lalu tekan Refresh.", True)
            return self.send_gate(chat_id, user["id"])
        if kind == "wac":  # tombol WA Checker
            return self.wa_callback(cq)
        try:
            if kind == "s":
                text, markup = self.countries_view(rest)
                self.safe_edit(chat_id, mid, text, markup)
            elif kind == "sp":  # halaman negara
                service, _, pg = rest.partition(":")
                text, markup = self.countries_view(service, int(pg) if pg.isdigit() else 0)
                self.safe_edit(chat_id, mid, text, markup)
            elif kind == "noop":
                pass
            elif kind == "bk":
                text, markup = self.services_view()
                self.safe_edit(chat_id, mid, text, markup)
            elif kind == "f":
                self.awaiting_search[user["id"]] = rest
                self.tg.send_message(chat_id, "Ketik nama negara (mis. <i>indonesia</i>):")
            elif kind == "c":
                service, _, country = rest.partition(":")
                self.tg.answer_callback(cq["id"], "Mengambil nomor...")
                self.start_session(user["id"], chat_id, service, country, reuse_message_id=mid)
                return
            elif kind == "fp":
                service, _, country = rest.partition(":")
                return self.start_file(cq, chat_id, user, service, country)
            elif kind == "fh":
                self.send_history(chat_id, user)
            elif kind == "bm":
                self.safe_edit(chat_id, mid, "↩️ Kembali ke menu utama.")
            elif kind == "bn":  # laporkan nomor yang belum dapat OTP sebagai bermasalah, lalu ganti nomor baru
                s = self.db.get_session(int(rest))
                if not s or s["user_id"] != user["id"]:
                    return self.tg.answer_callback(cq["id"], "Bukan sesi Anda.", True)
                if s["status"] != "active" or s["kind"] != "live":
                    return self.tg.answer_callback(cq["id"], "Sesi sudah berakhir.", True)
                bad = got_none(self.db.active_numbers(s["id"]))
                if not bad:
                    return self.tg.answer_callback(cq["id"], "Semua nomor sudah menerima OTP.", True)
                self.db.report_bad([n["number"] for n in bad], user["id"], s["service"], s["country"])
                self.tg.answer_callback(cq["id"], f"{len(bad)} nomor dilaporkan, mengganti dengan nomor baru...")
                self.start_session(user["id"], chat_id, s["service"], s["country"], reuse_message_id=mid)
                return
            elif kind in ("cn", "cc"):
                s = self.db.get_session(int(rest))
                if not s or s["user_id"] != user["id"]:
                    return self.tg.answer_callback(cq["id"], "Bukan sesi Anda.", True)
                if s["status"] != "active":
                    return self.tg.answer_callback(cq["id"], "Sesi sudah berakhir.", True)
                if kind == "cn":
                    self.tg.answer_callback(cq["id"], "Mengganti nomor...")
                    self.start_session(user["id"], chat_id, s["service"], s["country"], reuse_message_id=mid)
                    return
                text, markup = self.countries_view(s["service"])
                self.safe_edit(chat_id, mid, text, markup)
        except TgError as e:
            log.warning("callback error: %s", e)
        self.tg.answer_callback(cq["id"])

    # ------------------------------------------------------------- pesan
    def on_group_message(self, chat_id, text, message_id=None):
        """Di grup/channel bot tidak melayani apa pun. Perintah/menu yang dikirim di grup (biasanya spam /start@bot) dihapus bila bot
        punya hak hapus pesan; bot TIDAK membalas kecuali GROUP_REPLY=1 (itu pun dibatasi 1x per GROUP_NOTICE_SECONDS per grup)."""
        cmd = text.split()[0].split("@")[0]
        if cmd not in ("/start", "/star", "/menu", "/cekjoin", "/bantuan", "/help", "/panduan") and not MENU.get(norm(text)):
            return
        if config.GROUP_DELETE_COMMANDS and message_id is not None and not self.group_nodelete.get(chat_id):
            try:
                self.tg.call("deleteMessage", chat_id=chat_id, message_id=message_id)
            except Exception as e:
                self.group_nodelete[chat_id] = time.time()  # tak punya hak hapus: jangan coba lagi tiap pesan
                log.info("hapus pesan spam di %s gagal (jadikan bot admin dgn hak 'Hapus pesan'): %s", chat_id, e)
        if not config.GROUP_REPLY:
            return
        now = time.time()
        if now - self.group_notice.get(chat_id, 0) < config.GROUP_NOTICE_SECONDS:
            return
        self.group_notice[chat_id] = now
        self.tg.send_message(chat_id, "ℹ️ Bot ini hanya melayani lewat <b>chat pribadi</b>. Buka bot lalu tekan /start.",
                             reply_markup={"remove_keyboard": True})

    def on_message(self, m):
        user, chat_id = m.get("from", {}), m["chat"]["id"]
        text = (m.get("text") or "").strip()
        if not text:
            return
        if m["chat"].get("type", "private") != "private":  # bot hanya melayani chat pribadi
            return self.on_group_message(chat_id, text, m.get("message_id"))
        if config.ALLOWED_USER_IDS and user.get("id") not in config.ALLOWED_USER_IDS:
            return self.tg.send_message(chat_id, "⛔ Akses ditolak.")
        if text.split()[0].split("@")[0] in ("/wa", "/wachecker") and is_owner(user.get("id")):
            self.awaiting_search.pop(user["id"], None)   # owner: WA Checker manual (maks 500 nomor)
            return self.wa_checker(chat_id, user)
        if text.split()[0].split("@")[0] == "/diag" and user.get("id") in config.ADMIN_IDS:
            return self.cmd_diag(chat_id)
        if text.split()[0].split("@")[0] == "/guard" and user.get("id") in config.ADMIN_IDS:
            return self.cmd_guard(chat_id, text)
        if text.split("@")[0] == "/cekjoin":  # diagnosa; sengaja di luar gate
            return self.cmd_cekjoin(chat_id, user)
        if self.gate and self.send_gate(chat_id, user["id"]):  # belum join → tampilkan tombol JOIN
            return
        if text.split("@")[0] in ("/bantuan", "/help", "/panduan"):
            return self.tg.send_message(chat_id, GUIDE_FULL, reply_markup=REPLY_KB)
        if text.split("@")[0] in ("/start", "/star", "/menu"):
            self.awaiting_search.pop(user["id"], None)
            return self.cmd_start(chat_id, user)
        action = MENU.get(norm(text))
        if action:
            self.awaiting_search.pop(user["id"], None)
            self.awaiting_wa.pop(user["id"], None)
            return getattr(self, action)(chat_id, user)
        mode = self.awaiting_wa.get(user["id"])
        if mode == "pair":
            return self.wa_pair_run(chat_id, user["id"], text)
        if mode == "check":
            return self.wa_run(chat_id, user["id"], text)
        service = self.awaiting_search.pop(user["id"], None)
        if service:
            title, markup = self.search_view(service, text)
            return self.tg.send_message(chat_id, title, reply_markup=markup)

    # -------------------------------------------------------- wajib join
    def send_gate(self, chat_id, user_id, missing=None) -> bool:
        """Kirim pesan wajib-join bila user belum join. True bila user diblokir."""
        missing = self.gate.missing(user_id) if missing is None else missing
        if not missing:
            return False
        text, markup = self.gate.view(missing)
        self.tg.send_message(chat_id, text, reply_markup=markup)
        return True

    def on_refresh(self, cq, chat_id, mid, user):
        missing = self.gate.missing(user["id"], fresh=True) if self.gate else []
        if missing:
            self.tg.answer_callback(cq["id"], "Kamu belum join semua. Join dulu lalu tekan Refresh.", True)
            text, markup = self.gate.view(missing)
            return self.safe_edit(chat_id, mid, text, markup)
        self.tg.answer_callback(cq["id"], "✅ Verifikasi berhasil")
        self.safe_edit(chat_id, mid, "✅ <b>Verifikasi berhasil.</b> Terima kasih sudah join!")
        self.cmd_start(chat_id, user)

    def handle(self, upd):
        src = upd.get("message") or upd.get("callback_query") or {}
        msg = src.get("message") if "data" in src else src
        if msg and src.get("from") and (msg.get("chat") or {}).get("type", "private") == "private":
            try:
                self.touch(src["from"]["id"], msg["chat"]["id"])
            except Exception:
                log.exception("gagal mencatat pengguna")
        try:
            if "callback_query" in upd:
                cq = upd["callback_query"]
                if config.ALLOWED_USER_IDS and cq["from"]["id"] not in config.ALLOWED_USER_IDS:
                    return self.tg.answer_callback(cq["id"], "Akses ditolak.", True)
                self.on_callback(cq)
            elif "message" in upd:
                self.on_message(upd["message"])
            elif "chat_join_request" in upd:
                if self.gate and config.AUTO_APPROVE_JOIN:
                    self.gate.approve_request(upd["chat_join_request"])
        except ProviderError as e:  # mis. API Zenex down / key salah → beri tahu pengguna
            chat = (upd.get("message") or (upd.get("callback_query") or {}).get("message") or {}).get("chat", {})
            if upd.get("callback_query"):
                self.tg.answer_callback(upd["callback_query"]["id"])
            if chat.get("id"):
                self.tg.send_message(chat["id"], f"⚠️ {esc(e)}")

    # ----------------------------------------------------------- watcher
    def _apply_otps(self, s, found: dict, notify: bool = False) -> bool:
        """Simpan OTP dari hasil poll. Kode baru (resend) menimpa kode lama. True bila ada perubahan."""
        changed = False
        for n in self.db.active_numbers(s["id"]):
            otp = found.get(n["ref"])
            if not otp:
                continue
            sig = getattr(otp, "sig", "") or None
            # SMS baru = tanda pengenal berbeda (kode sama yang dikirim ulang juga dihitung baru). Data lama tanpa tanda → bandingkan kode.
            is_new = (sig != n["otp_sig"]) if (sig and n["otp_sig"]) else (str(otp) != n["otp"])
            if is_new:
                self.db.set_otp(n["id"], str(otp), sig)
                changed = True
                if notify and config.OTP_NOTIFY and s["kind"] == "live":
                    self._notify_otp(s, n, str(otp), (n["otp_count"] or 0) + 1)
                if self.feed:  # siarkan juga ke grup OTP (sekali per OTP baru)
                    self.feed.push(
                        {"service": s["service"], "country_iso": s["country"], "number": n["number"],
                         "code": otp, "text": self.provider.sms_text(n["ref"])}
                    )
        return changed

    def _notify_otp(self, s, n, otp: str, count: int):
        """Pesan baru (bernotifikasi) tiap OTP masuk; mengedit pesan sesi saja tidak membunyikan notifikasi."""
        try:
            self.tg.send_message(
                s["chat_id"],
                f"🔑 <b>OTP baru</b>{f' (kode ke-{count})' if count > 1 else ''}\n"
                f"{flag(s['country'])} <code>{esc(n['number'])}</code>",
                reply_markup={"inline_keyboard": [[btn(f"🔑 {otp}", GREEN, copy_text={"text": otp})]]},
            )
        except Exception as e:
            log.warning("gagal mengirim notifikasi OTP: %s", e)

    def _sync_session(self, s) -> bool:
        """Tarik OTP untuk satu sesi (dipakai tombol Cek OTP)."""
        refs = [n["ref"] for n in self.db.active_numbers(s["id"])]
        return bool(refs) and self._apply_otps(s, self.provider.poll(refs))

    def watch_once(self):
        now = time.time()
        sessions = self.db.active_sessions()
        for s in [s for s in sessions if now >= s["expires_at"]]:
            try:
                self.end_session(s, "expired", "⌛ sesi berakhir")
            except Exception:
                log.exception("gagal menutup sesi %s", s["id"])
        live = [s for s in sessions if now < s["expires_at"]]
        found = {}
        if live:  # satu panggilan poll untuk semua sesi (API Zenex mengembalikan SMS seluruh akun)
            refs = [n["ref"] for s in live for n in self.db.active_numbers(s["id"])]
            try:
                found = self.provider.poll(refs) if refs else {}
            except Exception as e:
                log.warning("poll OTP gagal: %s", e)
        for s in live:
            try:
                changed = self._apply_otps(s, found, notify=True)
                if s["message_id"] and (changed or now - self.last_edit.get(s["id"], 0) >= config.EDIT_INTERVAL):
                    text, markup = self.render_session(self.db.get_session(s["id"]))
                    self.safe_edit(s["chat_id"], s["message_id"], text, markup)
                    self.last_edit[s["id"]] = now
            except Exception:
                log.exception("watcher gagal untuk sesi %s", s["id"])

    def watch_loop(self):
        while not self.stop.is_set():
            try:
                self.watch_once()
                self.post_traffic_if_due()
                self.post_stock_if_changed()
                if time.time() - self._guard_checked >= 60:
                    self._guard_checked = time.time()
                    self.guard_eval()
            except Exception:
                log.exception("watch_loop")
            self.stop.wait(config.POLL_INTERVAL)

    # -------------------------------------------------------------- loop
    # ---- pemrosesan update paralel: tiap pengguna berurutan (FIFO), antar pengguna bersamaan ----
    def _user_key(self, upd):
        src = upd.get("message") or upd.get("callback_query") or upd.get("chat_join_request") or {}
        return (src.get("from") or {}).get("id", 0)

    def dispatch(self, upd):
        key = self._user_key(upd)
        with self._uq_lock:
            self._uq.setdefault(key, deque()).append(upd)
            if key in self._uq_busy:
                return
            self._uq_busy.add(key)
        self._pool.submit(self._drain, key)

    def _drain(self, key):
        while True:
            with self._uq_lock:
                q = self._uq.get(key)
                if not q:
                    self._uq.pop(key, None)
                    self._uq_busy.discard(key)
                    return
                upd = q.popleft()
            try:
                self.handle(upd)
            except Exception:
                log.exception("handle gagal: %s", upd)

    def run(self):
        threading.Thread(target=self.watch_loop, daemon=True).start()
        offset, backoff = 0, 1
        log.info("Bot berjalan (provider=%s, %d pekerja paralel)", config.PROVIDER, config.WORKERS)
        while True:
            try:
                for upd in self.tg.get_updates(offset):
                    offset = upd["update_id"] + 1
                    self.dispatch(upd)
                backoff = 1
            except KeyboardInterrupt:
                self.stop.set()
                return
            except Exception as e:
                log.warning("getUpdates error: %s (retry %ss)", e, backoff)
                time.sleep(backoff)
                backoff = min(backoff * 2, 30)


def setup_menu(tg, admin_ids=()):
    """Daftar perintah yang muncul saat mengetik "/" atau menekan tombol menu (☰) di chat bot, seperti bot VEXTOR."""
    user_cmds = [{"command": "start", "description": "Menu Utama"},
                 {"command": "bantuan", "description": "Cara mengambil OTP"},
                 {"command": "cekjoin", "description": "Cek status join grup & channel"}]
    admin_cmds = user_cmds + [{"command": "wa", "description": "WA Checker manual, maks 500 nomor (owner)"},
                              {"command": "diag", "description": "Diagnosa bot (admin)"},
                              {"command": "guard", "description": "Status penjaga kualitas negara (admin)"}]
    try:
        tg.call("setMyCommands", commands=user_cmds, scope={"type": "all_private_chats"})
        tg.call("setChatMenuButton", menu_button={"type": "commands"})
        for aid in list(admin_ids) + [o for o in OWNER_IDS if o not in admin_ids]:
            try:
                tg.call("setMyCommands", commands=admin_cmds, scope={"type": "chat", "chat_id": aid})
            except Exception as e:  # admin belum pernah /start ke bot → chat tidak ada, abaikan
                log.info("menu admin %s dilewati: %s", aid, e)
        log.info("Menu perintah bot dipasang: %s", ", ".join("/" + c["command"] for c in user_cmds))
    except Exception as e:
        log.warning("Gagal memasang menu perintah: %s", e)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not config.BOT_TOKEN:
        raise SystemExit("BOT_TOKEN belum diisi. Salin .env.example ke .env lalu isi token dari @BotFather.")
    tg = Tg(config.BOT_TOKEN, config.TELEGRAM_API_BASE)
    feed = None
    if config.OTP_GROUP_IDS:
        bot_url = config.BOT_URL
        if not bot_url:
            try:
                bot_url = "https://t.me/" + tg.call("getMe")["username"]
            except Exception as e:
                log.warning("getMe gagal, tombol Number tidak ditampilkan: %s", e)
        feed = GroupFeed(tg, config.OTP_GROUP_IDS, bot_url, config.DISCUSSION_URL,
                         config.GROUP_POST_INTERVAL, config.BUTTON_STYLE)
        feed.start()
    log.info("Konfigurasi dimuat dari: %s", config.ENV_FILE or "(tidak ada file .env — memakai environment)")
    gate = None
    if config.FORCE_JOIN:
        gate = Gate(tg, config.FORCE_JOIN, button_style=config.BUTTON_STYLE)
        gate.check_setup()
    else:
        log.warning("Force join NONAKTIF: FORCE_JOIN kosong (cek isi file .env di atas)")
    setup_menu(tg, config.ADMIN_IDS)
    start_wa_service()
    Bot(tg, DB(config.DB_PATH), make_provider(), feed, gate).run()


if __name__ == "__main__":
    main()
