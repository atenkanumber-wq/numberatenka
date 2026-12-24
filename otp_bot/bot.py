"""Bot Telegram nomor virtual + OTP.  Jalankan:  python bot.py"""
import asyncio
import atexit
import glob
import hashlib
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
from urllib.parse import quote

# Penjaga (keeper.py) dijalankan sebelum modul bot dimuat. Kalau config/token salah
# dan bot gagal start, Mini App tetap menampilkan halaman "Bot sedang offline".
if __name__ == "__main__" and os.getenv("KEEPER_CHILD") != "1":
    import keeper
    keeper.main()
    raise SystemExit(0)

import config
# DB_PATH dari .env (path absolut) diutamakan, supaya lokasi database tidak bergantung pada folder tempat bot dijalankan
if os.getenv("DB_PATH", "").strip():
    config.DB_PATH = os.getenv("DB_PATH").strip()
from countries import flag, name_of_iso
from db import DB
from gate import Gate
from groupfeed import GroupFeed, service_label
from providers import Provider, ProviderError, Stats, make_provider
from tgapi import Tg, TgError
import helpdesk
import ops
import webapp
import tg_checker
from referral import Referral
from ttl_messages import TtlMessages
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
ADMIN_PACKAGES_TOTAL = int(os.getenv("ADMIN_PACKAGES_TOTAL", "10"))              # total paket Get File untuk admin/owner
ADMIN_TELEGRAM_PACKAGES = int(os.getenv("ADMIN_TELEGRAM_PACKAGES", "4"))         # maksimal paket Telegram; sisanya diisi WhatsApp
FILE_FILTER_MAX = int(os.getenv("FILE_FILTER_MAX", "100"))          # maks isi file WhatsApp yang disaring "terdaftar" (butuh banyak cek WA)
FILE_FILTER_SECONDS = float(os.getenv("FILE_FILTER_SECONDS", "150"))  # batas waktu penyaringan satu file
# Lama sesi (menit). Sengaja memakai nama .env baru supaya tidak tertimpa SESSION_MINUTES lama (30) di config/.env.
SESSION_MIN_LIVE = float(os.getenv("SESSION_MINUTES_LIVE", "120"))    # Get Number: 2 jam
SESSION_MIN_FILE = float(os.getenv("SESSION_MINUTES_FILE", "1440"))   # Get File: 24 jam (admin/owner)
USER_SESSION_MIN = float(os.getenv("USER_SESSION_MINUTES", "60"))     # pengguna biasa: Get Number dan Get File 1 jam
USER_FILE_NUMBERS = int(os.getenv("USER_FILE_NUMBERS", "10"))         # isi satu file Get File untuk pengguna biasa
SHARED_WA_CHECKS_PER_HOUR = int(os.getenv("SHARED_WA_CHECKS_PER_HOUR", "1500"))   # batas cek/jam lewat WhatsApp owner untuk pengguna yang belum menautkan WhatsApp
LEADERBOARD_SIZE = int(os.getenv("LEADERBOARD_SIZE", "10"))                      # jumlah baris leaderboard
LEADERBOARD_INCLUDE_ADMINS = os.getenv("LEADERBOARD_INCLUDE_ADMINS", "0") == "1"   # admin/owner ikut peringkat? (default tidak)
SHARE_TEXT = os.getenv("REFERRAL_SHARE_TEXT", "Ambil nomor untuk OTP di bot ini 👇")
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip().rstrip("/")   # alamat HTTPS Mini App, mis. https://numberatenka27.kiospanel.my.id (kosong = Mini App mati)
WEBAPP_PORT = int(os.getenv("PORT") or os.getenv("SERVER_PORT") or "10071")   # port yang diberikan KiosPanel
WEBAPP_ADMIN_ONLY = os.getenv("WEBAPP_ADMIN_ONLY", "1") == "1"   # 1 = uji coba admin saja; 0 = semua pengguna
HELP_PUBLIC = os.getenv("HELP_PUBLIC", "1") == "1"                              # 1 = asisten bantuan untuk semua pengguna; set 0 di .env untuk batasi ke admin/owner lagi
HELP_ADMIN_USERNAME = os.getenv("HELP_ADMIN_USERNAME", "").strip().lstrip("@")   # username Telegram admin untuk tombol "Hubungi Admin" (tanpa @)
HEALTH_ALERTS = os.getenv("HEALTH_ALERTS", "1") == "1"                       # pemantau: kirim peringatan ke owner/admin
HEALTH_DOWN_SECONDS = float(os.getenv("HEALTH_DOWN_SECONDS", "180"))          # provider gagal terus selama ini → peringatan
HEALTH_SILENT_MINUTES = float(os.getenv("HEALTH_SILENT_MINUTES", "30"))       # tidak ada SMS masuk selama ini padahal ada yang menunggu
HEALTH_REALERT_MINUTES = float(os.getenv("HEALTH_REALERT_MINUTES", "60"))     # ulangi peringatan yang sama tiap sekian menit
BACKUP_ENABLED = os.getenv("BACKUP_ENABLED", "1") == "1"                       # cadangan database otomatis
BACKUP_EVERY_HOURS = float(os.getenv("BACKUP_EVERY_HOURS", "6"))              # jarak antar cadangan
BACKUP_KEEP = int(os.getenv("BACKUP_KEEP", "12"))                             # jumlah cadangan terbaru yang disimpan di server
BACKUP_DIR = os.getenv("BACKUP_DIR", "").strip()                              # kosong = folder "backup" di samping bot.db
BACKUP_SEND_OWNER = os.getenv("BACKUP_SEND_OWNER", "1") == "1"                # kirim file cadangan ke chat owner
BACKUP_SEND_EVERY_HOURS = float(os.getenv("BACKUP_SEND_EVERY_HOURS", "24"))   # jarak antar kiriman ke owner
LOW_STOCK_ALERT = os.getenv("LOW_STOCK_ALERT", "1") == "1"                    # peringatan bila nomor bebas satu layanan menipis
LOW_STOCK_MIN = int(os.getenv("LOW_STOCK_MIN", "50"))                         # di bawah jumlah ini = menipis (per layanan)
LOW_STOCK_CHECK_SECONDS = float(os.getenv("LOW_STOCK_CHECK_SECONDS", "300"))  # jarak pengecekan stok
ABUSE_MAX_REQ = int(os.getenv("ABUSE_MAX_REQ", "20"))                         # batas permintaan nomor per pengguna per jendela waktu (0 = mati)
ABUSE_WINDOW_SECONDS = float(os.getenv("ABUSE_WINDOW_SECONDS", "600"))
ABUSE_COOLDOWN_SECONDS = float(os.getenv("ABUSE_COOLDOWN_SECONDS", "300"))    # lama ditahan setelah melewati batas
HISTORY_DAYS = float(os.getenv("HISTORY_DAYS", "30"))                          # riwayat OTP pengguna: berapa hari ke belakang
HISTORY_PAGE = 8                                                              # jumlah OTP per halaman /riwayat
RELEASE_NOTE_MAX = 600                                                         # panjang maksimum catatan /rilis
EARN_ENABLED = os.getenv("EARN_ENABLED", "1") == "1"                          # saldo bayaran per OTP
EARN_PROVIDERS = [x.strip().lower() for x in os.getenv("EARN_PROVIDERS", "zenex").split(",") if x.strip()]   # provider yang OTP-nya dibayar
EARN_MAX_PER_DAY = int(os.getenv("EARN_MAX_PER_DAY", "300"))                  # batas OTP berbayar per pengguna per hari (0 = tanpa batas)
EARN_MAX_RATE_USD = float(os.getenv("EARN_MAX_RATE_USD", "5"))                # tarif di atas ini ditolak (anti salah ketik)
EARN_DEFAULT_MICRO = ops.parse_usd(os.getenv("EARN_DEFAULT_USD", "0.0009"), EARN_MAX_RATE_USD) or 0   # tarif bawaan per OTP bila /tarif belum mengatur (0 = tanpa tarif bawaan)
OUTAGE_NOTIFY = os.getenv("OUTAGE_NOTIFY", "1") != "0"                           # kabari pengguna yang gagal saat provider down, begitu pulih
REMIND_EXPIRE_ENABLED = os.getenv("REMIND_EXPIRE_ENABLED", "1") != "0"           # ingatkan user sebelum nomor habis (hanya yang belum dapat OTP)
REMIND_EXPIRE_MINUTES = max(1.0, float(os.getenv("REMIND_EXPIRE_MINUTES", "5")))  # berapa menit sebelum habis
MAINT_REMIND_HOURS = float(os.getenv("MAINT_REMIND_HOURS", "6"))              # ingatkan owner bila mode perawatan (tanpa batas waktu) masih aktif selama ini
MAINT_MSG_MAX = 300                                                           # panjang maksimum pesan perawatan
_MAINT_LOCK = threading.Lock()
QUICK_ENABLED = os.getenv("QUICK_ENABLED", "1") == "1"                         # tombol "pakai lagi" di layar Pilih Service
QUICK_COUNT = int(os.getenv("QUICK_COUNT", "3"))                              # jumlah pilihan terakhir yang ditampilkan
WATCH_ENABLED = os.getenv("WATCH_ENABLED", "1") == "1"                         # tombol "Kabari saya" saat stok habis
WATCH_MIN_STOCK = int(os.getenv("WATCH_MIN_STOCK", "5"))                      # kabari bila nomor bebas minimal sekian
WATCH_DAYS = float(os.getenv("WATCH_DAYS", "7"))                              # pantauan kedaluwarsa setelah sekian hari
WATCH_MAX_PER_USER = int(os.getenv("WATCH_MAX_PER_USER", "10"))
SCHEDULE_MAX_LATE_MINUTES = float(os.getenv("SCHEDULE_MAX_LATE_MINUTES", "120"))   # siaran terjadwal yang terlambat lebih dari ini (bot mati) dibatalkan
DAILY_SUMMARY = os.getenv("DAILY_SUMMARY", "1") == "1"                        # ringkasan harian ke owner
DAILY_SUMMARY_HOUR = int(os.getenv("DAILY_SUMMARY_HOUR", "22"))               # jam kirim ringkasan (zona waktu bot)
TG_NUM_TTL = 6 * 3600     # hasil cek 'terdaftar di Telegram' disimpan 6 jam
ADMIN_FILE_NUMBERS = int(os.getenv("ADMIN_FILE_NUMBERS", "1000"))   # isi satu file Get File untuk admin/owner (pengguna biasa: FILE_NUMBERS_PER_FILE)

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
        [btn("🎁 Referral", BLUE), btn("🏆 Leaderboard", BLUE)],
    ],
    "resize_keyboard": True,
    "is_persistent": True,
}

HELP_BTN_ROW = [btn("❓ Bantuan", BLUE)]
MENU = {"bantuan": "help_view", "getnumber": "get_number", "getfile": "get_file", "cekotp": "check_otp", "livetraffic": "live_traffic", "wachecker": "wa_checker",
        "referral": "referral_view", "leaderboard": "leaderboard_view"}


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
        self.awaiting_tg: dict[int, str] = {}       # owner: langkah login akun pengecek Telegram: phone/code/password
        self.tg_num: dict[str, tuple] = {}          # nomor (digit) -> (terdaftar di Telegram?, waktu)
        self.wa_last: dict[int, CheckResult] = {}   # user_id -> hasil cek WA terakhir
        self.wa_num: dict[str, tuple] = {}          # nomor (digit) -> (terdaftar?, waktu)  [mode otomatis]
        self.wa_link: dict[int, tuple] = {}         # user_id -> (tertaut?, waktu)          [mode otomatis]
        self.last_edit: dict[int, float] = {}       # session_id -> waktu edit terakhir
        self.stop = threading.Event()
        self.seen: dict[int, float] = {}             # user_id -> waktu terakhir dicatat ke tabel users
        self.bq: queue.Queue = queue.Queue(maxsize=50)   # antrean siaran ke chat pribadi
        self.pending_bc: dict = {}                       # /info: siaran menunggu konfirmasi admin {id: {...}}
        self.ttl = None                                  # jadwal hapus pesan otomatis (file pengguna biasa setelah sesi habis)
        try:
            self.ttl = TtlMessages(os.path.join(os.path.dirname(os.path.abspath(config.DB_PATH)), "ttl_messages.db"))
        except Exception:
            log.exception("Hapus-otomatis file tidak aktif (ttl_messages.db gagal dibuka)")
        self._help_last: dict[int, float] = {}
        self._health: dict[str, tuple] = {}              # peringatan pemantau yang sedang aktif: kunci → (waktu kirim, judul)
        self._health_at = 0.0
        self._stock_at = 0.0
        self._beat_at: dict[str, float] = {}
        self.abuse = ops.AbuseLimiter(ABUSE_MAX_REQ, ABUSE_WINDOW_SECONDS, ABUSE_COOLDOWN_SECONDS)
        self._stock_problems: dict[str, str] = {}
        self._ref_path = ""
        self.shared_checks: list = []                    # [(waktu, jumlah)] cek lewat WhatsApp owner (batas per jam)
        self.ref = None                                  # Referral + Leaderboard (referral.db); None = nonaktif
        self.ref_seen: dict[int, float] = {}
        self._bot_url_cache = ""
        try:
            ref_path = os.getenv("REFERRAL_DB_PATH", "").strip() or os.path.join(os.path.dirname(os.path.abspath(config.DB_PATH)), "referral.db")
            log.info("Leaderboard memakai referral.db: %s", os.path.abspath(ref_path))
            self._ref_path = os.path.abspath(ref_path)
            self.ref = Referral(ref_path)
            self.ref.seed_existing(list(self.db.broadcast_users()))   # pengguna lama tidak bisa dihitung sebagai referral
            self._referral_diag(ref_path)
            self._restore_referral_from_env()
        except Exception:
            log.exception("Referral/Leaderboard tidak aktif (referral.db gagal dibuka)")
            self.ref = None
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
    # ---- rilis fitur: menu pengguna diperbarui otomatis, tanpa harus menekan /start
    def release_info(self):
        """(nomor rilis, catatan) saat ini, di-cache 30 detik."""
        now = time.time()
        c = self.__dict__.get("_rel_cache")
        if c and now - c[0] < 30:
            return c[1], c[2]
        try:
            ver = int(float(self.db.get_meta("release_ver", 0) or 0))
            note = self.db.get_meta("release_note", "") or ""
        except Exception:
            ver, note = 0, ""
        self._rel_cache = (now, ver, note)
        return ver, note

    def release_text(self, note):
        return ("✨ <b>Pembaruan bot</b>\n\n" + (esc(note) if note else "Ada fitur baru dan perbaikan.") +
                "\n\n<i>Menu di bawah sudah diperbarui otomatis, tidak perlu menekan /start.</i>")

    def release_mark_seen(self, uid, ver=None):
        if not uid:
            return
        ver = self.release_info()[0] if ver is None else ver
        seen = self.__dict__.setdefault("_rel_seen", {})
        if ver and seen.get(uid, 0) < ver:
            seen[uid] = ver
            try:
                ops.release_mark(self.db, uid, ver)
            except Exception:
                log.exception("release_mark gagal")

    def ensure_fresh(self, uid, chat_id, text=""):
        """Kalau ada rilis baru yang belum diterima pengguna ini: kirim catatan + keyboard terbaru (sekali), lalu lanjut seperti biasa."""
        ver, note = self.release_info()
        if not ver or not uid:
            return
        seen = self.__dict__.setdefault("_rel_seen", {})
        have = seen.get(uid)
        if have is None:
            have = seen[uid] = ops.release_seen(self.db, uid)
        if have >= ver:
            return
        if (text or "").split(None, 1)[:1] and text.split()[0].split("@")[0] == "/start":
            return                       # /start sendiri sudah menampilkan menu terbaru (cmd_start menandai)
        self.release_mark_seen(uid, ver)
        self.tg.send_message(chat_id, self.release_text(note), reply_markup=self.kb_for(uid))

    def cmd_rilis(self, chat_id, user, text):
        """/rilis <catatan>: umumkan pembaruan. Semua pengguna otomatis menerima catatan + menu baru (yang aktif langsung, sisanya saat membuka bot)."""
        parts = text.split(None, 1)
        note = parts[1].strip() if len(parts) > 1 else ""
        ver, _old = self.release_info()
        if not note:
            return self.tg.send_message(
                chat_id,
                "✨ <b>Rilis pembaruan</b>\n\nKetik <code>/rilis catatan fitur baru</code>, contoh:\n"
                "<code>/rilis Tombol pakai lagi + riwayat OTP (/riwayat)</code>\n\n"
                "Pengguna otomatis dapat catatan itu dan menu terbaru, tanpa perlu menekan /start. "
                f"Rilis terakhir: #{ver}." )
        if len(note) > RELEASE_NOTE_MAX:
            return self.tg.send_message(chat_id, f"Catatan terlalu panjang ({len(note)} huruf). Maksimal {RELEASE_NOTE_MAX}.")
        n_act = len(ops.active_chat_ids(self.db, time.time() - 7 * 86400))
        n_all = ops.release_count_pending(self.db, ver + 1)
        rid = hashlib.md5(f"{time.time()}{chat_id}".encode()).hexdigest()[:8]
        pend = self.__dict__.setdefault("pending_rl", {})
        for k in [k for k, v in pend.items() if time.time() - v["t"] >= 900]:
            pend.pop(k, None)
        pend[rid] = {"note": note, "uid": user["id"], "t": time.time()}
        self.tg.send_message(
            chat_id, f"{self.release_text(note)}\n\n— — —\nIni pratinjau pesan untuk pengguna (rilis #{ver + 1}).",
            reply_markup={"inline_keyboard": [
                [btn(f"🚀 Kirim ke yang aktif 7 hari ({n_act})", GREEN, callback_data=f"rl:ok:{rid}")],
                [btn(f"📝 Simpan saja, tampil saat pengguna membuka bot ({n_all})", BLUE, callback_data=f"rl:sv:{rid}")],
                [btn("❌ Batal", RED, callback_data=f"rl:no:{rid}")]]})

    def on_release_choice(self, cq, chat_id, mid, user, rest):
        if user["id"] not in config.ADMIN_IDS and not is_owner(user["id"]):
            return self.tg.answer_callback(cq["id"], "Akses ditolak.", True)
        act, _, rid = rest.partition(":")
        item = self.__dict__.setdefault("pending_rl", {}).pop(rid, None)
        if not item:
            return self.tg.answer_callback(cq["id"], "Konfirmasi kedaluwarsa. Ketik /rilis lagi.", True)
        if act not in ("ok", "sv"):
            self.tg.answer_callback(cq["id"], "Dibatalkan.")
            return self.safe_edit(chat_id, mid, "❌ Rilis dibatalkan.")
        ver = self.release_info()[0] + 1
        self.db.set_meta("release_ver", ver)
        self.db.set_meta("release_note", item["note"])
        self._rel_cache = None
        self.release_mark_seen(user["id"], ver)
        if act == "sv":
            self.tg.answer_callback(cq["id"], "Tersimpan.")
            return self.safe_edit(chat_id, mid, f"📝 Rilis #{ver} tersimpan. Pengguna akan menerimanya otomatis saat membuka bot.")
        self.tg.answer_callback(cq["id"], "Mengirim…")
        self.safe_edit(chat_id, mid, f"🚀 Rilis #{ver} sedang dikirim ke pengguna aktif 7 hari. Sisanya menerima saat membuka bot. Anda akan diberi tahu saat selesai.")
        threading.Thread(target=self.release_push, args=(ver, item["note"], chat_id), daemon=True, name="rilis").start()

    def release_push(self, ver, note, report_to=None):
        ok = bad = 0
        text = self.release_text(note)
        ids = ops.active_chat_ids(self.db, time.time() - 7 * 86400)
        for uid in ids:
            if (config.ALLOWED_USER_IDS and uid not in config.ALLOWED_USER_IDS) or ops.release_seen(self.db, uid) >= ver:
                continue
            for attempt in range(2):
                try:
                    self.tg.send_message(uid, text, reply_markup=self.kb_for(uid))
                    self.release_mark_seen(uid, ver)
                    ok += 1
                    break
                except TgError as e:
                    if e.retry_after and attempt == 0:
                        time.sleep(min(e.retry_after, 30))
                        continue
                    if e.code in (400, 403):
                        self.db.mark_blocked(uid)
                    bad += 1
                    break
                except Exception:
                    bad += 1
                    break
            time.sleep(config.BROADCAST_INTERVAL)
        log.info("[rilis] #%s: %d terkirim, %d gagal", ver, ok, bad)
        if report_to:
            try:
                self.tg.send_message(report_to, f"✅ <b>Rilis #{ver} selesai</b>\nTerkirim langsung: <b>{ok}</b> • Gagal: {bad}\n"
                                                f"Sisanya menerima otomatis saat membuka bot ({ops.release_count_pending(self.db, ver)} pengguna).")
            except Exception:
                pass

    # ---- saldo bayaran per OTP
    def rate_text(self, service, iso) -> str:
        """Tarif per OTP untuk pengumuman stok: tarif asli kalau sudah diatur, kalau belum teks bawaan (STOCK_RATE_TEXT)."""
        try:
            micro = (ops.rate_lookup(self.db, service, iso) or EARN_DEFAULT_MICRO) if EARN_ENABLED else 0
        except Exception:
            micro = 0
        return ops.fmt_usd(micro) if micro else config.STOCK_RATE_TEXT

    def earn_eligible(self, ref) -> bool:
        """OTP dari provider yang masuk EARN_PROVIDERS (bawaan: Zenex) saja yang dibayar."""
        try:
            p = self.provider._owner(ref) if hasattr(self.provider, "_owner") else self.provider
            name = f"{getattr(p, 'label', '')} {type(p).__name__}".lower()
            return any(k in name for k in EARN_PROVIDERS)
        except Exception:
            return False

    def earn_for(self, s, n) -> int:
        """Catat bayaran untuk OTP pertama sebuah nomor. Mengembalikan mikro-dolar yang dicatat (0 = tidak dibayar)."""
        if not (EARN_ENABLED and EARN_PROVIDERS and self.earn_eligible(n["ref"])):
            return 0
        try:
            micro = ops.rate_lookup(self.db, s["service"], s["country"]) or EARN_DEFAULT_MICRO
            if not micro:
                return 0
            return ops.earn_credit(self.db, s["user_id"], n["id"], s["service"], s["country"], micro,
                                   daily_max=EARN_MAX_PER_DAY, tz=config.TIMEZONE)
        except Exception:
            log.exception("gagal mencatat saldo")
            return 0

    def cmd_saldo(self, chat_id, user):
        if not EARN_ENABLED:
            return self.tg.send_message(chat_id, "Fitur saldo sedang tidak aktif.")
        sm = ops.earn_summary(self.db, user["id"], tz=config.TIMEZONE)
        lines = [f"💰 <b>Saldo kamu: {ops.fmt_usd(sm['total'])}</b>",
                 f"Hari ini: {ops.fmt_usd(sm['today'])} ({sm['count_today']} OTP) • Total: {sm['count']} OTP berbayar"]
        rec = ops.earn_recent(self.db, user["id"], 8)
        if rec:
            lines += ["", "<b>Terakhir masuk</b>"]
            for r in rec:
                lines.append(f"+{ops.fmt_usd(r['micro'])} • {esc(self._service_name(r['service']))} {flag(r['country'])} {esc(country_label(r['country']))} • {self._hist_time(r['at'])}")
        else:
            lines += ["", "Belum ada. Setiap OTP dari nomor yang berbayar akan menambah saldo otomatis."]
        extra = f", maksimal {EARN_MAX_PER_DAY} OTP berbayar per hari" if EARN_MAX_PER_DAY else ""
        lines.append(f"\n<i>Saldo tercatat otomatis{extra}. Pencairan belum dibuka, kamu akan diberi tahu saat tersedia.</i>")
        self.tg.send_message(chat_id, "\n".join(lines))

    def cmd_tarif(self, chat_id, text):
        """/tarif (owner): atur bayaran per OTP. /tarif <layanan|*> <negara ISO|*> <dolar|hapus>."""
        parts = text.split()[1:]
        if len(parts) == 3:
            sv, cc, val = parts
            names = {s.code.lower(): s.code for s in self.provider.services()}
            names.update({s.name.lower(): s.code for s in self.provider.services()})
            if sv != "*":
                sv = names.get(sv.lower())
                if not sv:
                    return self.tg.send_message(chat_id, "Layanan tidak dikenal. Pilihan: " + ", ".join(sorted({c for c in names.values()})) + " atau *")
            cc = cc.upper() if cc != "*" else "*"
            if cc != "*" and not re.fullmatch(r"[A-Z]{2}", cc):
                return self.tg.send_message(chat_id, "Negara harus kode 2 huruf (mis. MY, ID) atau *.")
            if val.lower() in ("hapus", "del", "0"):
                ok = ops.rate_del(self.db, sv, cc)
                return self.tg.send_message(chat_id, "🗑️ Tarif dihapus." if ok else "Tarif itu memang belum ada.")
            micro = ops.parse_usd(val, EARN_MAX_RATE_USD)
            if micro is None:
                return self.tg.send_message(chat_id, f"Nilai tidak valid. Pakai dolar, misalnya <code>0.0009</code> (maksimal ${EARN_MAX_RATE_USD:g}).")
            ops.rate_set(self.db, sv, cc, micro)
            who = "semua layanan" if sv == "*" else self._service_name(sv)
            where = "semua negara" if cc == "*" else f"{flag(cc)} {esc(country_label(cc))}"
            return self.tg.send_message(chat_id, f"✅ Tarif {esc(who)} • {where}: <b>{ops.fmt_usd(micro)}</b> per OTP.")
        rows = ops.rate_list(self.db)
        out = ["💲 <b>Tarif bayaran per OTP</b> (hanya OTP dari: " + ", ".join(EARN_PROVIDERS) + ")", ""]
        for sv, cc, m in rows[:40]:
            out.append(f"{'semua layanan' if sv == '*' else esc(self._service_name(sv))} • {'semua negara' if cc == '*' else esc(country_label(cc)) + ' (' + cc + ')'}: {ops.fmt_usd(m)}")
        out.append(f"Tarif bawaan (bila tidak ada yang cocok di atas): {ops.fmt_usd(EARN_DEFAULT_MICRO)}" if EARN_DEFAULT_MICRO
                   else "Tanpa tarif bawaan: OTP tanpa tarif di atas tidak dibayar.")
        if len(rows) > 40:
            out.append(f"…dan {len(rows) - 40} lagi")
        out += ["", "<b>Cara atur</b>", "<code>/tarif whatsapp MY 0.0009</code> (layanan + negara)", "<code>/tarif whatsapp * 0.0005</code> (semua negara layanan itu)",
                "<code>/tarif * * 0.0003</code> (semua layanan)", "<code>/tarif whatsapp MY hapus</code>", "Yang paling spesifik dipakai lebih dulu.",
                "", "<code>/saldouser</code> ringkasan semua, <code>/saldouser 123456</code> satu pengguna."]
        self.tg.send_message(chat_id, "\n".join(out))

    def cmd_saldouser(self, chat_id, text):
        parts = text.split()[1:]
        if parts and parts[0].lstrip("-").isdigit():
            uid = int(parts[0])
            sm = ops.earn_summary(self.db, uid, tz=config.TIMEZONE)
            return self.tg.send_message(chat_id, f"👤 <a href=\"tg://user?id={uid}\">{uid}</a>\nSaldo: <b>{ops.fmt_usd(sm['total'])}</b> ({sm['count']} OTP berbayar)\n"
                                                 f"Hari ini: {ops.fmt_usd(sm['today'])} ({sm['count_today']} OTP)")
        tt = ops.earn_totals(self.db)
        out = [f"💰 <b>Total saldo pengguna: {ops.fmt_usd(tt['total'])}</b>", f"{tt['count']} OTP berbayar • {tt['users']} pengguna", "", "<b>10 teratas</b>"]
        for uid, micro, n in ops.earn_top(self.db, 10):
            out.append(f"<a href=\"tg://user?id={uid}\">{uid}</a>: {ops.fmt_usd(micro)} ({n} OTP)")
        if not tt["count"]:
            out.append("Belum ada.")
        out.append("\n<i>Ini kewajiban bayarmu ke pengguna kalau pencairan dibuka.</i>")
        self.tg.send_message(chat_id, "\n".join(out))

    # ---- mode perawatan
    def maint_state(self):
        """Status perawatan dari database ({'msg','since','until','remind'} atau None), di-cache 5 detik."""
        now = time.time()
        c = self.__dict__.get("_maint_cache")
        if c and now - c[0] < 5:
            return c[1]
        st = None
        try:
            raw = self.db.get_meta("maint")
            st = json.loads(raw) if raw else None
        except Exception:
            st = None
        self._maint_cache = (now, st or None)
        return st or None

    def maint_set(self, st):
        self.db.set_meta("maint", json.dumps(st) if st else "")
        self._maint_cache = None

    def maint_active(self) -> bool:
        st = self.maint_state()
        if not st:
            return False
        until = st.get("until") or 0
        if until and time.time() >= until:
            self.maint_end()                     # waktu habis: akhiri otomatis
            return False
        return True

    def maint_blocks(self, uid) -> bool:
        return bool(uid) and not (uid in config.ADMIN_IDS or is_owner(uid)) and self.maint_active()

    def maint_text(self) -> str:
        st = self.maint_state() or {}
        until = st.get("until") or 0
        eta = f"\nPerkiraan kembali: <b>{datetime.fromtimestamp(until, config.TIMEZONE):%H:%M} WIB</b>" if until else ""
        return ("🔧 <b>Bot sedang perawatan</b>\n" + esc(st.get("msg") or "Kami sedang merapikan bot.") + eta +
                "\n\nNomor yang sedang berjalan tetap menerima OTP. Kamu akan diberi tahu saat bot kembali normal.")

    def maint_reply(self, src, msg):
        """Pengguna biasa saat perawatan: beri tahu (maks 1 pesan per 20 detik), catat untuk dikabari nanti."""
        uid, chat_id = src["from"]["id"], msg["chat"]["id"]
        try:
            ops.maint_wait_add(self.db, uid, chat_id)
        except Exception:
            log.exception("maint_wait_add gagal")
        if "data" in src:
            self.tg.answer_callback(src["id"], "🔧 Bot sedang perawatan. Coba lagi nanti.", True)
        last = self.__dict__.setdefault("_maint_told", {})
        now = time.time()
        if now - last.get(uid, 0) < 20:
            return
        last[uid] = now
        if len(last) > 5000:
            last.clear()
        self.tg.send_message(chat_id, self.maint_text())

    def maint_api(self, user):
        """Jalur API Mini App: pengguna biasa dapat pesan perawatan, admin tetap bisa."""
        try:
            if self.maint_blocks(int(user["id"])):
                return {"ok": False, "maintenance": True, "error": __import__("html").unescape(re.sub(r"<[^>]+>", "", self.maint_text().replace("\n\n", " ").replace("\n", " ")))}
        except Exception:
            log.exception("maint_api")
        return None

    def maint_end(self, report_to=None) -> int:
        """Matikan mode perawatan dan kabari pengguna yang sempat mencoba. Mengembalikan jumlah yang akan dikabari."""
        with _MAINT_LOCK:
            if not self.maint_state():
                return -1
            self.maint_set(None)
        waiters = ops.maint_wait_take(self.db)
        threading.Thread(target=self._maint_notify_end, args=(waiters, report_to), daemon=True, name="maint-end").start()
        return len(waiters)

    def _maint_notify_end(self, waiters, report_to):
        ok = 0
        for uid, chat in waiters:
            try:
                self.tg.send_message(chat, "✅ <b>Bot sudah kembali normal.</b> Silakan coba lagi.", reply_markup=self.kb_for(uid))
                ok += 1
            except Exception as e:
                log.info("kabar perawatan selesai ke %s gagal: %s", chat, e)
            time.sleep(config.BROADCAST_INTERVAL)
        log.info("[perawatan] selesai, %d dari %d pengguna dikabari", ok, len(waiters))
        for rid in ([report_to] if report_to else sorted(set(OWNER_IDS))):
            try:
                self.tg.send_message(rid, f"✅ <b>Mode perawatan selesai.</b> {ok} pengguna yang sempat mencoba sudah dikabari.")
            except Exception:
                pass

    def cmd_perawatan(self, chat_id, text):
        """/perawatan on [30m|2j|14:00] [pesan] • /perawatan off • /perawatan (status)."""
        parts = text.split(None, 1)
        arg = parts[1].strip() if len(parts) > 1 else ""
        head, _, rest = arg.partition(" ")
        st = self.maint_state() if self.maint_active() else None
        if head.lower() in ("off", "mati", "selesai"):
            if not st:
                return self.tg.send_message(chat_id, "Mode perawatan memang sedang tidak aktif.")
            n = self.maint_end(report_to=chat_id)
            return self.tg.send_message(chat_id, f"✅ Mode perawatan dimatikan. Mengabari {n} pengguna yang sempat mencoba…")
        if head.lower() in ("on", "aktif", "nyala"):
            now = time.time()
            rest = rest.strip()
            tok, _, tail = rest.partition(" ")
            until = 0.0
            dur = ops.parse_duration(tok)
            if dur:
                until, rest = now + dur, tail.strip()
            elif re.fullmatch(r"\d{1,2}:\d{2}", tok):
                until = ops.parse_clock(tok, config.TIMEZONE, now) or 0.0
                if not until:
                    return self.tg.send_message(chat_id, "Jam tidak valid. Contoh: <code>/perawatan on 14:30 Sedang update</code>")
                rest = tail.strip()
            if len(rest) > MAINT_MSG_MAX:
                return self.tg.send_message(chat_id, f"Pesan terlalu panjang ({len(rest)} huruf). Maksimal {MAINT_MSG_MAX}.")
            self.maint_set({"msg": rest, "since": now, "until": until, "remind": now})
            end = f"Berakhir otomatis pukul <b>{datetime.fromtimestamp(until, config.TIMEZONE):%H:%M} WIB</b>." if until else "Tidak ada batas waktu, matikan dengan <code>/perawatan off</code>."
            return self.tg.send_message(chat_id, "🔧 <b>Mode perawatan AKTIF.</b>\nPengguna biasa melihat pesan perawatan dan dicatat untuk dikabari nanti. "
                                                 "Admin dan owner tetap bisa memakai bot. Nomor yang sedang berjalan tetap menerima OTP.\n" + end +
                                                 "\n\n<i>Pratinjau untuk pengguna:</i>\n" + self.maint_text())
        if st:
            since = datetime.fromtimestamp(st.get("since") or time.time(), config.TIMEZONE)
            end = f"Berakhir otomatis {datetime.fromtimestamp(st['until'], config.TIMEZONE):%H:%M} WIB." if st.get("until") else "Tanpa batas waktu."
            return self.tg.send_message(chat_id, f"🔧 <b>Mode perawatan AKTIF</b> sejak {since:%d/%m %H:%M} WIB. {end}\n"
                                                 f"Pengguna menunggu kabar: {ops.maint_wait_count(self.db)}\n\nMatikan: <code>/perawatan off</code>")
        self.tg.send_message(chat_id, "🟢 Mode perawatan <b>tidak aktif</b>.\n\n<b>Cara pakai</b>\n<code>/perawatan on</code>\n"
                                      "<code>/perawatan on 30m Sedang update server</code> (otomatis selesai 30 menit lagi)\n"
                                      "<code>/perawatan on 2j</code> (2 jam)\n<code>/perawatan on 14:30 Kembali sebentar lagi</code> (sampai jam 14:30 WIB)\n"
                                      "<code>/perawatan off</code>\n\nSaat aktif, pengguna biasa melihat pesan perawatan. Admin dan owner tetap bisa memakai bot, "
                                      "dan pengguna yang sempat mencoba dikabari otomatis saat selesai.")

    def quick_rows(self, user_id) -> list:
        """Tombol 'pakai lagi': layanan+negara yang terakhir dipakai pengguna, hanya yang masih ada stoknya."""
        if not (QUICK_ENABLED and user_id and QUICK_COUNT > 0):
            return []
        try:
            names = {s.code: s.name for s in self.provider.services()}
            cache: dict = {}
            rows = []
            for sv, cc in ops.recent_combos(self.db, user_id, QUICK_COUNT * 4):
                if sv not in names:
                    continue
                if sv not in cache:
                    cache[sv] = {c.code: c for c in self.visible_countries(sv)}
                c = cache[sv].get(cc)
                if c is None or c.stock < 1:
                    continue
                rows.append([btn(f"🔁 {names[sv]} {flag(cc)} {c.name} ({c.stock})", GREEN, callback_data=f"c:{sv}:{cc}")])
                if len(rows) >= QUICK_COUNT:
                    break
            return rows
        except Exception:
            log.exception("quick_rows gagal")
            return []

    def services_view(self, user_id=None):
        cells = [btn(f"{s.name} ({s.stock})", BLUE, callback_data=f"s:{s.code}") for s in self.provider.services()]
        rows = [cells[i:i + 2] for i in range(0, len(cells), 2)]     # 2 kolom (kiri-kanan), bukan 1 kolom panjang
        quick = self.quick_rows(user_id)
        if quick:
            return "▪️ <b>Pilih Service</b>\n🔁 <i>Pilihan terakhirmu di atas, sekali tekan langsung dapat nomor.</i>", {"inline_keyboard": quick + rows}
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
            f"Menunggu OTP masuk... (Sesi: {self.session_minutes(s['user_id'], 'live'):g} Menit, sisa ±{left} mnt)",
        ]
        if got:
            lines.append(f"✅ OTP masuk: {got}/{len(nums)}")
        if config.GUIDE and not got:
            lines.append(GUIDE_SHORT)
        lines.append(f"Last sync: {now_str()}")
        owner = is_owner(s["user_id"])
        auto = self.wa_auto_on(s["user_id"])   # admin/owner juga: nomor terdaftar WhatsApp diberi tanda hijau (uji coba admin)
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
        if not self.is_admin_user(user_id):
            ok_req, wait, notify, n_req = self.abuse.check(user_id)
            if not ok_req:
                if notify:
                    self.abuse_notify(user_id, n_req)
                return self._reply(chat_id, reuse_message_id, f"⏳ Terlalu banyak permintaan nomor. Tunggu ±{max(1, (wait + 59) // 60)} menit lalu coba lagi.")
        old = self.db.active_session_of(user_id)
        if old:
            same_msg = reuse_message_id is not None and old["message_id"] == reuse_message_id
            self.end_session(old, "closed", "sesi diganti", edit=not same_msg)
        if self.is_hidden(service, country):
            return self._reply(chat_id, reuse_message_id, "⚠️ Negara ini sedang dinonaktifkan sementara karena OTP-nya jarang masuk. Pilih negara lain.")
        try:
            got = self.provider.acquire(service, country, config.NUMBERS_PER_REQUEST)
        except ProviderError as e:
            self.outage_note(user_id, chat_id)
            return self._reply(chat_id, reuse_message_id, f"⚠️ {esc(e)}", self.watch_markup(user_id, service, country))
        except Exception:
            log.exception("acquire gagal")
            self.outage_note(user_id, chat_id, force=True)
            return self._reply(chat_id, reuse_message_id, "⚠️ Provider sedang bermasalah, coba lagi sebentar.")
        if not got:
            return self._reply(chat_id, reuse_message_id, "⚠️ Stok nomor habis untuk negara ini.", self.watch_markup(user_id, service, country))
        sid = self.db.create_session(user_id, chat_id, service, country, self.session_minutes(user_id, "live"))
        self.db.add_numbers(sid, [(n.number, n.ref) for n in got])
        if self.wa_auto_on(user_id):   # WA Checker otomatis (gaya ZTEX); admin/owner juga ikut bila WhatsApp-nya tertaut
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

    def _reply(self, chat_id, message_id, text, markup=None):
        if message_id:
            self.safe_edit(chat_id, message_id, text, markup)
        else:
            self.tg.send_message(chat_id, text, **({"reply_markup": markup} if markup else {}))

    # ---- "Kabari saya" saat stok habis
    def watch_markup(self, user_id, service, country):
        if not WATCH_ENABLED:
            return None
        if ops.watch_has(self.db, user_id, service, country):
            return {"inline_keyboard": [[btn("🔕 Batal kabari", RED, callback_data=f"wx:{service}:{country}")]]}
        return {"inline_keyboard": [[btn("🔔 Kabari saya kalau stok ada", GREEN, callback_data=f"wt:{service}:{country}")]]}

    def _service_name(self, code):
        try:
            return next((s.name for s in self.provider.services() if s.code == code), code.upper())
        except Exception:
            return code.upper()

    def on_watch(self, cq, chat_id, mid, user, kind, rest):
        if not WATCH_ENABLED:
            return self.tg.answer_callback(cq["id"], "Fitur ini sedang dimatikan.", True)
        uid = user["id"]
        if kind == "wx" and rest == "all":
            n = ops.watch_remove(self.db, uid)
            self.tg.answer_callback(cq["id"], f"{n} pantauan dihapus.")
            return self.safe_edit(chat_id, mid, *self.watch_list_view(uid))
        service, _, country = rest.partition(":")
        if not service or not country:
            return self.tg.answer_callback(cq["id"])
        if kind == "wt":
            res = ops.watch_add(self.db, uid, chat_id, service, country, WATCH_MAX_PER_USER)
            if res == "limit":
                return self.tg.answer_callback(cq["id"], f"Maksimal {WATCH_MAX_PER_USER} pantauan. Hapus dulu lewat /kabari.", True)
            self.tg.answer_callback(cq["id"], "Siap! Kamu akan dikabari saat stok ada." if res == "ok" else "Sudah dipantau.")
        else:
            ops.watch_remove(self.db, uid, service, country)
            self.tg.answer_callback(cq["id"], "Pantauan dibatalkan.")
        try:
            if mid and cq.get("message", {}).get("text", "").startswith("🔔 Pantauan stok"):
                return self.safe_edit(chat_id, mid, *self.watch_list_view(uid))
            self.tg.call("editMessageReplyMarkup", chat_id=chat_id, message_id=mid, reply_markup=self.watch_markup(uid, service, country))
        except Exception:
            log.debug("edit tombol kabari gagal", exc_info=True)

    def watch_list_view(self, uid):
        items = ops.watch_list(self.db, uid)
        if not items:
            return ("🔔 Pantauan stok\n\nBelum ada. Kalau stok suatu negara habis, tekan tombol "
                    "<b>Kabari saya</b> di pesan stok habis, nanti bot memberi tahu saat stok ada.", {"inline_keyboard": []})
        rows = [[btn(f"🔕 {self._service_name(sv)} {country_label(cc)}", RED, callback_data=f"wx:{sv}:{cc}")] for sv, cc in items]
        rows.append([btn("Hapus semua", RED, callback_data="wx:all")])
        return (f"🔔 Pantauan stok ({len(items)})\n\nKamu akan dikabari sekali saat stok tersedia. Tekan salah satu untuk membatalkan.",
                {"inline_keyboard": rows})

    def cmd_kabari(self, chat_id, user):
        text, markup = self.watch_list_view(user["id"])
        self.tg.send_message(chat_id, text, **({"reply_markup": markup} if markup["inline_keyboard"] else {}))

    # ---- riwayat OTP pengguna
    def _hist_time(self, ts) -> str:
        if not ts:
            return "-"
        dt = datetime.fromtimestamp(ts, config.TIMEZONE)
        return f"{dt:%H:%M}" if dt.date() == datetime.now(config.TIMEZONE).date() else f"{dt:%d/%m %H:%M}"

    def history_view(self, uid, offset=0):
        since = time.time() - HISTORY_DAYS * 86400
        total = ops.otp_history_count(self.db, uid, since)
        if not total:
            return (f"📜 <b>Riwayat OTP</b>\n\nBelum ada kode OTP dalam {HISTORY_DAYS:g} hari terakhir. "
                    "Ambil nomor lewat menu utama, kodenya akan tersimpan di sini.", None)
        offset = max(0, min(int(offset), max(0, total - 1)))
        rows = ops.otp_history(self.db, uid, HISTORY_PAGE, offset, since)
        lines = [f"📜 <b>Riwayat OTP</b> ({offset + 1}–{offset + len(rows)} dari {total})", ""]
        for r in rows:
            lines.append(f"{flag(r['country'])} {esc(country_label(r['country']))} • {esc(self._service_name(r['service']))} • {self._hist_time(r['at'])}")
            lines.append(f"   <code>{esc(r['number'])}</code> → <code>{esc(r['otp'])}</code>")
        lines.append(f"\n<i>Menampilkan {HISTORY_DAYS:g} hari terakhir. Ketuk nomor atau kode untuk menyalin.</i>")
        nav = []
        if offset > 0:
            nav.append(btn("◀️ Lebih baru", GREEN, callback_data=f"rw:{max(0, offset - HISTORY_PAGE)}"))
        if offset + HISTORY_PAGE < total:
            nav.append(btn("Lebih lama ▶️", GREEN, callback_data=f"rw:{offset + HISTORY_PAGE}"))
        return "\n".join(lines), ({"inline_keyboard": [nav]} if nav else None)

    def cmd_riwayat(self, chat_id, user):
        text, markup = self.history_view(user["id"])
        self.tg.send_message(chat_id, text, **({"reply_markup": markup} if markup else {}))

    def on_history_page(self, cq, chat_id, mid, user, rest):
        self.tg.answer_callback(cq["id"])
        try:
            off = int(rest)
        except ValueError:
            return
        text, markup = self.history_view(user["id"], off)
        self.safe_edit(chat_id, mid, text, markup)

    def webapp_history(self, user, body) -> dict:
        uid = int(user["id"])
        since = time.time() - HISTORY_DAYS * 86400
        rows = ops.otp_history(self.db, uid, 50, 0, since)
        return {"ok": True, "total": ops.otp_history_count(self.db, uid, since), "days": HISTORY_DAYS,
                "rows": [{"number": r["number"], "otp": r["otp"], "service": self._service_name(r["service"]),
                          "label": f"{flag(r['country'])} {country_label(r['country'])}", "time": self._hist_time(r["at"])} for r in rows]}

    def watch_tick(self, now):
        """Kabari pemantau bila stok negara yang mereka pantau sudah ada (sekali saja, lalu pantauan dihapus)."""
        if not WATCH_ENABLED:
            return
        ops.watch_expire(self.db, now - WATCH_DAYS * 86400)
        combos = ops.watch_combos(self.db)
        if not combos:
            return
        for service, country in combos:
            try:
                c = next((x for x in self.visible_countries(service) if x.code == country), None)
            except Exception:
                continue
            if c is None or c.stock < WATCH_MIN_STOCK:
                continue
            users = ops.watch_take(self.db, service, country)
            name = self._service_name(service)
            text = (f"🔔 <b>Stok tersedia!</b>\n{country_label(country)} — {esc(name)}: <b>{c.stock}</b> nomor siap.\n"
                    "Tekan tombol di bawah untuk mengambil nomor sebelum habis.")
            markup = {"inline_keyboard": [[btn(f"Getnumber {name}", GREEN, callback_data=f"c:{service}:{country}")]]}
            sent = 0
            for uid, chat in users:
                if config.ALLOWED_USER_IDS and chat not in config.ALLOWED_USER_IDS:
                    continue
                try:
                    self.tg.send_message(chat, text, reply_markup=markup)
                    sent += 1
                except Exception as e:
                    log.info("kabari stok ke %s gagal: %s", chat, e)
                time.sleep(config.BROADCAST_INTERVAL)
            log.info("[kabari] stok %s %s ada (%s): %d dari %d pemantau diberi tahu", service, country, c.stock, sent, len(users))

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
    def help_on(self, user_id) -> bool:
        return HELP_PUBLIC or self.is_admin_user(user_id)

    def kb_for(self, user_id):
        """Keyboard menu bawah: tombol Bantuan dan Mini App muncul sesuai hak pengguna. Menu ☰ (perintah) tidak diubah."""
        rows = [list(r) for r in REPLY_KB["keyboard"]]
        if self.help_on(user_id):
            rows.append(HELP_BTN_ROW)
        if WEBAPP_URL and self.webapp_allowed(user_id):
            rows.append([{"text": "📱 Mini App"}])   # teks biasa; tombol inline di bawah yang membuka Mini App
        if rows == REPLY_KB["keyboard"]:
            return REPLY_KB
        return {**REPLY_KB, "keyboard": rows}

    # ------------------------------------------- Telegram Mini App (v1)
    def webapp_allowed(self, uid) -> bool:
        return self.is_admin_user(uid) if WEBAPP_ADMIN_ONLY else True

    def webapp_data(self, user) -> dict:
        """Data untuk halaman Mini App: hanya milik pengguna yang initData-nya sudah diverifikasi."""
        uid = int(user["id"])
        name = " ".join(x for x in (user.get("first_name", ""), user.get("last_name", "")) if x).strip() or "Pengguna"
        s = self.db.active_session_of(uid)
        numbers, session = [], None
        auto = self.wa_auto_on(uid)
        if s:
            nums = self.db.active_numbers(s["id"])
            if auto:
                self.wa_check_numbers(uid, [n["number"] for n in nums])
            numbers = [{"number": n["number"], "otp": n["otp"] or "",
                        "wa": self.wa_num_status(n["number"]) if auto else None} for n in nums]
            session = {"label": f"{flag(s['country'])} {self.country_name(s['service'], s['country'])}",
                       "left_min": max(0, int((s["expires_at"] - time.time()) // 60))}
        total, active = self.ref.referral_stats(uid) if self.ref else (0, 0)
        base = self._bot_link()
        return {"user": {"id": uid, "name": name, "username": user.get("username", "") or ""},
                "numbers": numbers, "session": session, "wa_linked": auto, "admin": self.is_admin_user(uid),
                "referral": {"link": f"{base}?start=ref_{uid}" if base else "", "total": total, "active": active}}

    def webapp_catalog(self, user) -> dict:
        """Layanan dan negara yang bisa diambil dari Mini App (hanya yang tampil di menu bot)."""
        services, countries = [], {}
        for sv in self.provider.services():
            cs = self.visible_countries(sv.code)
            if not cs:
                continue
            services.append({"code": sv.code, "name": sv.name, "stock": sv.stock})
            countries[sv.code] = [{"code": c.code, "name": c.name, "stock": c.stock, "flag": flag(c.code)} for c in cs]
        return {"services": services, "countries": countries}

    def webapp_take(self, user, body) -> dict:
        """Ambil nomor dari Mini App. Memakai jalur yang sama dengan tombol negara di chat, jadi OTP tetap masuk ke chat."""
        uid = int(user["id"])
        service = str((body or {}).get("service", ""))
        country = str((body or {}).get("country", ""))
        cat = self.webapp_catalog(user)
        if country not in {c["code"] for c in cat["countries"].get(service, [])}:
            return {"ok": False, "error": "Layanan atau negara tidak valid."}
        self.start_session(uid, uid, service, country, reuse_message_id=None)   # chat privat: chat_id = user id
        s = self.db.active_session_of(uid)
        if s and s["service"] == service and s["country"] == country:
            return {"ok": True, "data": self.webapp_data(user)}
        return {"ok": False, "error": "Nomor belum bisa diambil (stok habis atau negara sedang dinonaktifkan). Lihat pesan di chat bot."}

    def webapp_replace(self, user, body) -> dict:
        """Ganti satu nomor dari Mini App. Hanya nomor yang belum menerima OTP."""
        uid = int(user["id"])
        number = str((body or {}).get("number", ""))
        s = self.db.active_session_of(uid)
        if not s or s["kind"] != "live":
            return {"ok": False, "error": "Tidak ada sesi aktif yang bisa diganti."}
        target = next((n for n in self.db.active_numbers(s["id"]) if n["number"] == number), None)
        if target is None:
            return {"ok": False, "error": "Nomor itu tidak ada di sesi aktif kamu."}
        if target["otp"]:
            return {"ok": False, "error": "Nomor ini sudah menerima OTP, jadi tidak bisa diganti."}
        return self._webapp_swap(user, s, [target])

    def webapp_replace_all(self, user, body) -> dict:
        """Ganti semua nomor yang belum menerima OTP sekaligus. Nomor yang sudah ber-OTP tetap ada."""
        uid = int(user["id"])
        s = self.db.active_session_of(uid)
        if not s or s["kind"] != "live":
            return {"ok": False, "error": "Tidak ada sesi aktif yang bisa diganti."}
        targets = [n for n in self.db.active_numbers(s["id"]) if not n["otp"]]
        if not targets:
            return {"ok": False, "error": "Tidak ada nomor yang bisa diganti. Semua nomor sudah menerima OTP."}
        return self._webapp_swap(user, s, targets)

    def _webapp_swap(self, user, s, targets) -> dict:
        """Ganti nomor-nomor (belum ber-OTP) dengan nomor baru dari provider. Jumlah nomor di sesi tetap."""
        uid = int(user["id"])
        self.db.report_bad([n["number"] for n in targets], uid, s["service"], s["country"])
        try:
            got = self.provider.acquire(s["service"], s["country"], len(targets))
        except ProviderError as e:
            return {"ok": False, "error": str(e)}
        except Exception:
            log.exception("Mini App: ganti nomor gagal")
            return {"ok": False, "error": "Provider sedang bermasalah, coba lagi sebentar."}
        if not got:
            return {"ok": False, "error": "Stok nomor habis untuk negara ini."}
        for old in targets[:len(got)]:   # nomor lama keluar dari daftar sesi
            self.db.deactivate_number(s["id"], old["id"])
        self.db.add_numbers(s["id"], [(n.number, n.ref) for n in got])
        if self.wa_auto_on(uid):
            self.wa_check_numbers(uid, [n.number for n in got])
        try:   # perbarui juga pesan sesi di chat supaya daftar nomornya sama
            s2 = self.db.get_session(s["id"])
            if s2 and s2["message_id"]:
                text, markup = self.render_session(s2)
                self.safe_edit(uid, s2["message_id"], text, markup)
        except Exception:
            log.exception("Mini App: pesan sesi gagal diperbarui")
        return {"ok": True, "data": self.webapp_data(user), "replaced": len(got), "wanted": len(targets)}

    def webapp_wa_pair(self, user, body) -> dict:
        """Minta kode pairing WA Checker dari Mini App (sama dengan tombol WA CHECKER di bot)."""
        uid = int(user["id"])
        phone = str((body or {}).get("phone", ""))[:32]
        last = self.__dict__.setdefault("_wa_pair_at", {})
        if time.time() - last.get(uid, 0) < 20:
            return {"ok": False, "error": "Tunggu sebentar sebelum meminta kode lagi."}
        last[uid] = time.time()
        try:
            code = get_checker().pair(uid, phone)
        except WaError as e:
            return {"ok": False, "error": str(e)}
        return {"ok": True, "code": code}

    def webapp_wa_status(self, user, body) -> dict:
        """Cek apakah WhatsApp sudah tertaut. Dipanggil Mini App selama menunggu kode dimasukkan di HP."""
        uid = int(user["id"])
        linked, phone = self.wa_status(uid)
        prev = self.wa_link.get(uid, (None, 0))[0]
        if linked:
            self.wa_link[uid] = (True, time.time())
            if prev is not True:   # baru tertaut: warnai nomor di sesi aktif
                try:
                    self.wa_refresh_session(uid)
                except Exception:
                    log.exception("Mini App: gagal mewarnai sesi setelah pairing")
        return {"ok": True, "linked": bool(linked), "phone": phone or ""}

    def webapp_remove(self, user, body) -> dict:
        """Hapus satu nomor dari daftar sesi. Nomor tidak dikembalikan ke provider; berlaku juga untuk nomor yang sudah dapat OTP."""
        uid = int(user["id"])
        number = str((body or {}).get("number", ""))
        s = self.db.active_session_of(uid)
        if not s or s["kind"] != "live":
            return {"ok": False, "error": "Tidak ada sesi aktif."}
        target = next((n for n in self.db.active_numbers(s["id"]) if n["number"] == number), None)
        if target is None:
            return {"ok": False, "error": "Nomor itu tidak ada di sesi aktif kamu."}
        self.db.deactivate_number(s["id"], target["id"])
        try:
            s2 = self.db.get_session(s["id"])
            if s2 and s2["message_id"]:
                text, markup = self.render_session(s2)
                self.safe_edit(uid, s2["message_id"], text, markup)
        except Exception:
            log.exception("Mini App: pesan sesi gagal diperbarui")
        return {"ok": True, "data": self.webapp_data(user)}

    def start_webapp(self):
        routes = {
            "POST /api/replace": lambda user, body: self.webapp_replace(user, body),
            "POST /api/remove": lambda user, body: self.webapp_remove(user, body),
            "POST /api/replace_all": lambda user, body: self.webapp_replace_all(user, body),
            "POST /api/wa_pair": lambda user, body: self.webapp_wa_pair(user, body),
            "GET /api/wa_status": lambda user, body: self.webapp_wa_status(user, body),
            "GET /api/me": lambda user, body: self.webapp_data(user),
            "GET /api/history": lambda user, body: self.webapp_history(user, body),
            "GET /api/admin": lambda user, body: self.webapp_admin(user, body),
            "GET /api/catalog": lambda user, body: self.webapp_catalog(user),
            "POST /api/take": lambda user, body: self.webapp_take(user, body),
        }
        def guarded(fn):
            return lambda user, body: self.maint_api(user) or fn(user, body)
        routes = {k: guarded(v) for k, v in routes.items()}
        try:
            webapp.start(WEBAPP_PORT, routes, self.webapp_allowed, config.BOT_TOKEN)
        except Exception:
            log.exception("Mini App gagal dijalankan (port %s)", WEBAPP_PORT)

    def help_kb(self, current=None):
        kb = helpdesk.keyboard(current, btn=btn, blue=BLUE)
        if HELP_ADMIN_USERNAME:
            kb["inline_keyboard"].append([btn("💬 Hubungi Admin", GREEN, url="https://t.me/" + HELP_ADMIN_USERNAME)])
        return kb

    def help_view(self, chat_id, user):
        self.tg.send_message(chat_id, helpdesk.MENU_TEXT, reply_markup=self.help_kb())

    def help_free_text(self, chat_id, user, text):
        """Teks bebas dari pengguna → jawaban otomatis yang paling cocok; kalau tidak cocok, tampilkan menu topik (maks 1x/menit)."""
        code = helpdesk.match(text)
        if code == "wachecker":
            return self.wa_checker(chat_id, user)
        if code:
            return self.tg.send_message(chat_id, helpdesk.answer(code, HELP_ADMIN_USERNAME), reply_markup=self.help_kb(code))
        now = time.time()
        if now - self._help_last.get(user["id"], 0) < 60:
            return
        self._help_last[user["id"]] = now
        self.tg.send_message(chat_id, helpdesk.FALLBACK, reply_markup=self.help_kb())

    def cmd_start(self, chat_id, user):
        self.release_mark_seen(user.get("id"))
        name = esc(user.get("first_name", ""))
        self.tg.send_message(
            chat_id,
            f"Halo <b>{name}</b> 👋\nTekan <b>Get Number</b> untuk mengambil nomor, lalu tunggu OTP masuk."
            + ("\n\n" + GUIDE_FULL if config.GUIDE else ""),
            reply_markup=self.kb_for(user.get("id")),
        )

    def get_number(self, chat_id, user):
        text, markup = self.services_view(user.get("id"))
        self.tg.send_message(chat_id, text, reply_markup=markup)

    # ------------------------------------------------------- Get File (paket)
    def is_admin_user(self, user_id) -> bool:
        return user_id in config.ADMIN_IDS or is_owner(user_id)

    def top_packages(self, n, user_id=None):
        """Kombinasi service+negara dengan stok/hits terbesar. Admin/owner: paket WhatsApp DAN Telegram (masing-masing teratas)."""
        if user_id is not None and self.is_admin_user(user_id):
            def part_of(code):
                part = []
                for sv in self.provider.services():
                    if sv.code != code:
                        continue
                    for c in self.visible_countries(sv.code):
                        if len(f"fp:{sv.code}:{c.code}".encode()) <= 64:
                            part.append((c.stock, sv, c))
                part.sort(key=lambda t: -t[0])
                return part
            tg = part_of("telegram")[:ADMIN_TELEGRAM_PACKAGES]          # Telegram: yang ada (maks ADMIN_TELEGRAM_PACKAGES)
            wa = part_of("whatsapp")[:max(0, ADMIN_PACKAGES_TOTAL - len(tg))]   # WhatsApp mengisi sisa sampai total
            return wa + tg
        combos = []
        for sv in self.provider.services():
            if config.FILE_SERVICES and sv.code not in config.FILE_SERVICES:
                continue
            for c in self.visible_countries(sv.code):
                if len(f"fp:{sv.code}:{c.code}".encode()) <= 64:  # batas callback_data Telegram
                    combos.append((c.stock, sv, c))
        combos.sort(key=lambda t: -t[0])
        return combos[:n]

    def file_size_for(self, user_id) -> int:
        """Jumlah nomor per file: admin/owner lebih banyak (ADMIN_FILE_NUMBERS), pengguna biasa mengikuti config."""
        return ADMIN_FILE_NUMBERS if (user_id in config.ADMIN_IDS or is_owner(user_id)) else USER_FILE_NUMBERS

    def session_minutes(self, user_id, kind="live") -> float:
        """Lama sesi: admin/owner Get Number 120 mnt & Get File 24 jam; pengguna biasa 60 mnt untuk keduanya."""
        if self.is_admin_user(user_id):
            return SESSION_MIN_FILE if kind == "file" else SESSION_MIN_LIVE
        return USER_SESSION_MIN

    def tg_num_status(self, number):
        hit = self.tg_num.get(self._wa_key(number))
        if hit and time.time() - hit[1] < TG_NUM_TTL:
            return hit[0]
        return None

    def tg_check_numbers(self, numbers) -> None:
        """Cek nomor ke Telegram lewat akun pengecek. Tidak pernah error; yang gagal dicek dibiarkan tanpa status."""
        todo = [k for k in dict.fromkeys(self._wa_key(n) for n in numbers) if k and self.tg_num_status(k) is None]
        if not todo:
            return
        try:
            res = tg_checker.get_tg().check(todo)
            now = time.time()
            for k, v in res.items():
                self.tg_num[k] = (bool(v), now)
        except tg_checker.TgError as e:
            log.info("Cek Telegram dilewati: %s", e)
        except Exception:
            log.exception("Cek Telegram gagal")
        if len(self.tg_num) > 20000:
            cut = time.time() - TG_NUM_TTL
            self.tg_num = {k: v for k, v in self.tg_num.items() if v[1] > cut}

    def shared_checker_uid(self):
        """WhatsApp owner yang sudah tertaut, dipakai menyaring file pengguna yang belum menautkan WhatsApp-nya sendiri."""
        for o in sorted(OWNER_IDS):
            try:
                if self.wa_auto_on(o):
                    return o
            except Exception:
                continue
        return None

    def _shared_check(self, owner_uid, numbers) -> None:
        """Cek lewat WhatsApp owner, dibatasi SHARED_WA_CHECKS_PER_HOUR per jam supaya akun owner tidak dibanting.
        Melewati batas → nomor tidak dicek (status kosong), file jatuh ke mode 'belum disaring'."""
        todo = [n for n in numbers if self.wa_num_status(n) is None]
        if not todo:
            return
        now = time.time()
        self.shared_checks = [(t, c) for t, c in self.shared_checks if now - t < 3600]
        if sum(c for _t, c in self.shared_checks) + len(todo) > SHARED_WA_CHECKS_PER_HOUR:
            log.warning("Batas cek WhatsApp bersama (%d/jam) tercapai", SHARED_WA_CHECKS_PER_HOUR)
            return
        self.shared_checks.append((now, len(todo)))
        self.wa_check_numbers(owner_uid, todo)

    def acquire_registered(self, uid, service, country, want, kind="wa", checker_uid=None):
        """Ambil nomor lalu simpan hanya yang TERDAFTAR (kind 'wa': WhatsApp milik uid; kind 'tg': Telegram lewat akun pengecek).
        Return (nomor, jumlah_dicek, jumlah_gagal_dicek)."""
        keep, seen, checked, unknown = [], set(), 0, 0
        deadline = time.time() + FILE_FILTER_SECONDS
        per = 20 if kind == "wa" else 40
        status = self.wa_num_status if kind == "wa" else self.tg_num_status
        for _round in range(6):
            if len(keep) >= want or time.time() > deadline:
                break
            if kind == "wa" and not self.wa_auto_on(checker_uid or uid):
                break
            try:
                batch = self.provider.acquire(service, country, max((want - len(keep)) * 3, 20))
            except ProviderError:
                if keep or checked:
                    break
                raise
            new = [n for n in batch if n.number not in seen]
            if not new:
                break
            seen.update(n.number for n in new)
            for i in range(0, len(new), per):
                if kind == "wa" and checker_uid and checker_uid != uid:
                    self._shared_check(checker_uid, [n.number for n in new[i:i + per]])
                elif kind == "wa":
                    self.wa_check_numbers(uid, [n.number for n in new[i:i + per]])
                else:
                    self.tg_check_numbers([n.number for n in new[i:i + per]])
            bad_round = 0
            for n in new:
                checked += 1
                st = status(n.number)
                if st is True:
                    keep.append(n)
                elif st is None:
                    unknown += 1
                    bad_round += 1
            if bad_round == len(new):      # pengecek tidak menjawab sama sekali → hentikan, jangan buang nomor lagi
                break
        return keep[:want], checked, unknown

    def tg_filter_on(self) -> bool:
        """Penyaringan 'terdaftar di Telegram' aktif bila library + akun pengecek siap."""
        t = tg_checker.get_tg()
        return t.installed() and t.configured() and t.is_ready()

    def packages_view(self, user_id):
        pk = self.top_packages(config.FILE_PACKAGES, user_id)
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
            f"Tiap file berisi ±{self.file_size_for(user_id)} nomor. Pilih paket di bawah."
            + (f"\n⏳ Sesi file {self.session_minutes(user_id, 'file'):g} menit. Setelah sesi habis, file otomatis terhapus dan kode OTP "
               "tidak akan muncul lagi di bot; ambil lagi lewat Get File." if not self.is_admin_user(user_id) else "")
            + ("\n🟦 File WhatsApp hanya berisi nomor yang <b>terdaftar</b> di WhatsApp (maks "
               f"{min(self.file_size_for(user_id), FILE_FILTER_MAX)} nomor)." if (self.wa_auto_on(user_id) or self.shared_checker_uid() is not None) else "")
            + ("\n🟦 File Telegram hanya berisi nomor yang <b>terdaftar</b> di Telegram (maks "
               f"{min(self.file_size_for(user_id), FILE_FILTER_MAX)} nomor)." if self.is_admin_user(user_id) and self.tg_filter_on() else "")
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
        self.tg.answer_callback(cq["id"], f"⏳ Mengambil {self.file_size_for(uid)} nomor…")
        # di thread terpisah: mengambil N nomor = N panggilan API, tidak boleh memblokir pengguna lain
        threading.Thread(target=self._make_file, args=(chat_id, user, service, country), daemon=True, name="makefile").start()

    def _make_file(self, chat_id, user, service, country):
        uid, want = user["id"], self.file_size_for(user["id"])
        # file WhatsApp hanya berisi nomor terdaftar bila WhatsApp pengguna (admin maupun biasa) sudah tertaut; kalau belum: file biasa + petunjuk
        chk_uid = None
        if service == "whatsapp":
            chk_uid = uid if self.wa_auto_on(uid) else self.shared_checker_uid()   # WhatsApp sendiri; kalau belum tertaut → WhatsApp owner
        filt = chk_uid is not None
        # admin/owner: file Telegram disaring lewat akun pengecek Telegram (bila sudah login); kalau belum, file biasa + peringatan
        filt_tg = service == "telegram" and self.is_admin_user(uid) and self.tg_filter_on()
        if filt or filt_tg:
            want = min(want, FILE_FILTER_MAX)
        notice = None
        try:
            with self.file_sem:
                sname = next((x.name for x in self.provider.services() if x.code == service), service.upper())
                cname = self.country_name(service, country)
                idx = self.file_counts.get((uid, service, country), 0) + 1
                label = f"{cname} {idx:02d} [{sname}]"
                notice = self.tg.send_message(
                    chat_id, f"⏳ Menyiapkan file <b>{esc(label)}</b> ({want} nomor"
                             + (", disaring: hanya yang terdaftar di WhatsApp — butuh sekitar 1 menit" if filt else "")
                            + (", disaring: hanya yang terdaftar di Telegram — butuh sekitar 1-2 menit" if filt_tg else "") + ")…")["message_id"]
                if self.is_hidden(service, country):
                    self.file_last.pop(uid, None)
                    return self.safe_edit(chat_id, notice, "⚠️ Paket ini sedang dinonaktifkan sementara karena OTP-nya jarang masuk. Pilih paket lain.")
                note_wa = ""
                if service == "telegram" and self.is_admin_user(uid):
                    note_wa = "\n⚠️ Belum disaring: akun pengecek Telegram belum aktif (owner: /tglogin, lalu /tgstatus)."
                elif service == "whatsapp" and not filt and not self.is_admin_user(uid):
                    note_wa = "\nℹ️ File ini belum disaring karena pengecek WhatsApp sedang tidak aktif."
                try:
                    if filt:
                        got, checked, unknown = self.acquire_registered(uid, service, country, want, checker_uid=chk_uid)
                        if not got and checked and unknown >= checked:      # penyaringan WA gagal total → kirim file biasa
                            filt = False
                            note_wa = "\n⚠️ Penyaringan WhatsApp gagal, file ini belum disaring."
                            got = self.provider.acquire(service, country, want)
                        elif filt:
                            note_wa = (f"\n🟦 Semua nomor terdaftar di WhatsApp (dari {checked} nomor yang dicek)."
                                       if got else f"\n⚠️ Dari {checked} nomor yang dicek, tidak ada yang terdaftar di WhatsApp.")
                    elif filt_tg:
                        got, checked, unknown = self.acquire_registered(uid, service, country, want, kind="tg")
                        if not got and checked and unknown >= checked:      # cek Telegram gagal total → file biasa
                            filt_tg = False
                            note_wa = "\n⚠️ Penyaringan Telegram gagal (mungkin kena batas Telegram), file ini belum disaring."
                            got = self.provider.acquire(service, country, want)
                        else:
                            note_wa = (f"\n🟦 Semua nomor terdaftar di Telegram (dari {checked} nomor yang dicek)."
                                       if got else f"\n⚠️ Dari {checked} nomor yang dicek, tidak ada yang terdaftar di Telegram.")
                    else:
                        got = self.provider.acquire(service, country, want)
                except ProviderError as e:
                    self.file_last.pop(uid, None)  # gagal total: jangan hitung cooldown
                    return self.safe_edit(chat_id, notice, f"⚠️ {esc(e)}")
                if not got:
                    self.file_last.pop(uid, None)
                    return self.safe_edit(chat_id, notice, ("⚠️ Tidak ada nomor terdaftar di WhatsApp yang ditemukan sekarang. Coba lagi nanti." if filt
                                                      else "⚠️ Tidak ada nomor terdaftar di Telegram yang ditemukan sekarang. Coba lagi nanti." if filt_tg
                                                      else "⚠️ Stok nomor habis untuk paket ini."))
                smin = self.session_minutes(uid, "file")
                sid = self.db.create_session(uid, chat_id, service, country, smin, kind="file")
                self.db.add_numbers(sid, [(n.number, n.ref) for n in got])
                self.file_counts[(uid, service, country)] = idx
                base = re.sub(r"[^A-Za-z0-9]+", "_", f"{cname} {sname} {country}-{idx:02d}").strip("_")
                caption = (
                    f"📥 {flag(country)} {cname} {idx:02d} [{sname}]\n{len(got)} nomor"
                    + (f" (diminta {want})" if len(got) < want else "")
                    + f" • sesi {smin:g} menit ({smin / 60:g} jam).\nOTP yang masuk dikirim ke grup OTP dan bisa dicek lewat Cek OTP."
                    + note_wa
                )
                regular = not self.is_admin_user(uid)
                if regular:
                    caption += ("\n\n⏳ Setelah sesi habis, file ini otomatis terhapus dan kode OTP tidak akan muncul lagi di bot. "
                                "Perlu lagi? Ambil lewat Get File.")
                doc = self.tg.send_document(chat_id, f"{base}_{len(got)}nomor.txt", ("\n".join(n.number for n in got) + "\n").encode(), caption=caption)
                self.safe_edit(chat_id, notice, f"✅ File <b>{esc(label)}</b> siap ({len(got)} nomor).")
                if regular and self.ttl:      # pengguna biasa: file (dan pesan statusnya) dihapus otomatis saat sesi habis
                    try:
                        self.ttl.add(chat_id, [(doc or {}).get("message_id"), notice], time.time() + smin * 60 + 5)
                    except Exception:
                        log.exception("gagal menjadwalkan hapus file")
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
            f"💲 | RATE PER OTP {esc(self.rate_text(service, iso))}"
        )
        if private:
            return text, {"inline_keyboard": [[{"text": f"Getnumber {sname}", "callback_data": f"s:{service}", "style": "success"}]]}
        url = getattr(self.feed, "bot_url", "")
        markup = {"inline_keyboard": [[{"text": f"Getnumber {sname}", "url": url, "style": "success"}]]} if url else None
        return text, markup

    # ------------------------------------------------ range baru iVAS → admin pilih layanan
    def _ivas_instances(self):
        try:
            from ivas import IvasProvider
        except Exception:
            return []
        ps = getattr(self.provider, "providers", None) or [self.provider]
        out = []
        for p in ps:
            out += [a for a in getattr(p, "accounts", [p])] if hasattr(p, "accounts") else [p]
        return [p for p in out if isinstance(p, IvasProvider)]

    def _range_meta(self, key, default):
        try:
            return json.loads(self.db.get_meta(key) or "")
        except (ValueError, TypeError):
            return default

    def check_new_ranges(self):
        """Range baru di akun iVAS: sembunyikan dari pengguna, lalu tanya admin lewat tombol untuk layanan apa.
        Setelah dipilih, range masuk layanan itu dan pengumuman NEW STOCK ADD keluar otomatis (post_stock_if_changed)."""
        inst = self._ivas_instances()
        if not inst:
            return
        import ivas
        cur: dict = {}
        for p in inst:
            for r, (n, iso) in p.range_stats().items():
                c = cur.get(r, (0, iso))
                cur[r] = (c[0] + n, iso)
        held = set(self._range_meta("range_held", []))
        ivas.HELD.clear()
        ivas.HELD.update(held)
        if not cur:
            return
        raw = self.db.get_meta("range_snapshot")
        snap = self._range_meta("range_snapshot", None) if raw else None
        self.db.set_meta("range_snapshot", json.dumps({r: n for r, (n, _i) in cur.items()}))
        if snap is None:
            return                      # pengecekan pertama hanya mencatat
        fresh = []
        for r, (n, iso) in cur.items():
            if r in held or ivas.range_mapped(r):
                continue
            added = n - snap.get(r, 0)
            if added > 0:
                fresh.append((r, n, iso, added, r not in snap))
        newr = [f for f in fresh if f[4]]
        for r, n, iso, added, _is_new in newr:      # range baru: sembunyikan dulu dari pengguna
            held.add(r)
            ivas.HELD.add(r)
        if len(newr) > 1:                           # beberapa range baru sekaligus (mis. add 500 = 5 x 100) → SATU pertanyaan
            self.send_range_prompt(None, 0, "", group=[(r, n, iso) for r, n, iso, _a, _i in newr[:30]], hidden=True)
        elif newr:
            r, n, iso, added, _i = newr[0]
            self.send_range_prompt(r, n, iso, added, hidden=True)
        for r, n, iso, added, is_new in [f for f in fresh if not f[4]][:10]:
            self.send_range_prompt(r, n, iso, added, hidden=False)
        if fresh:
            self.db.set_meta("range_held", json.dumps(sorted(held)))

    def send_range_prompt(self, r, n, iso, added=None, hidden=False, chat_ids=None, group=None):
        import ivas
        names = [g[0] for g in group] if group else [r]
        rid = hashlib.md5("|".join(names).encode("utf-8")).hexdigest()[:8]
        ids = self._range_meta("range_ids", {})
        ids[rid] = names if group else r
        if len(ids) > 300:
            ids = dict(list(ids.items())[-300:])
        self.db.set_meta("range_ids", json.dumps(ids))
        svcs = ivas._services()
        btns = [{"text": sv.upper(), "callback_data": f"rg:{rid}:{sv}", "style": "success"} for sv in svcs]
        rows = [btns[i:i + 2] for i in range(0, len(btns), 2)]
        rows.append([{"text": "Semua layanan (tanpa pemetaan)", "callback_data": f"rg:{rid}:*"}])
        head = "📦 <b>Range baru di iVAS</b>" if hidden else "📦 <b>Range iVAS belum punya layanan</b>"
        plus = f" (+{added})" if added else ""
        if group:
            tot = sum(g[1] for g in group)
            lst = "\n".join(f"{flag(g[2])} {esc(g[0])} • {g[1]} nomor" for g in group[:12])
            more = f"\n… dan {len(group) - 12} range lain" if len(group) > 12 else ""
            body = f"<b>{len(group)} range, total {tot} nomor</b>\n{lst}{more}"
        else:
            body = f"{flag(iso)} <b>{esc(r)}</b> • {n} nomor{plus}"
        text = (f"{head}\n{body}\n\nUntuk layanan apa nomor ini?"
                + ("\n<i>Sebelum dipilih, range ini disembunyikan dari pengguna.</i>" if hidden else ""))
        for aid in (chat_ids or (set(config.ADMIN_IDS) | set(OWNER_IDS))):
            try:
                self.tg.send_message(aid, text, reply_markup={"inline_keyboard": rows})
            except Exception as e:
                log.warning("gagal kirim pilihan range ke %s: %s", aid, e)

    def on_range_choice(self, cq, chat_id, mid, user, rest):
        import ivas
        if user["id"] not in config.ADMIN_IDS and not is_owner(user["id"]):
            return self.tg.answer_callback(cq["id"], "Akses ditolak.", True)
        rid, _, svc = rest.partition(":")
        r = self._range_meta("range_ids", {}).get(rid)
        if not r:
            return self.tg.answer_callback(cq["id"], "Range tidak dikenal (sudah kedaluwarsa).", True)
        names = r if isinstance(r, list) else [r]
        if svc != "*" and svc not in ivas._services():
            return self.tg.answer_callback(cq["id"], "Layanan tidak dikenal.", True)
        try:
            for nm in names:
                ivas.assign_range(nm, svc)
        except OSError as e:
            log.warning("gagal menyimpan ivas_layanan.json: %s", e)
            return self.tg.answer_callback(cq["id"], "Gagal menyimpan pemetaan (cek izin file).", True)
        held = set(self._range_meta("range_held", []))
        for nm in names:
            held.discard(nm)
            ivas.HELD.discard(nm)
        self.db.set_meta("range_held", json.dumps(sorted(held)))
        self.tg.answer_callback(cq["id"], "Tersimpan ✅")
        where = svc.upper() if svc != "*" else "semua layanan"
        label = f"{len(names)} range" if len(names) > 1 else esc(names[0])
        self.safe_edit(chat_id, mid, f"✅ <b>{label}</b> → <b>{esc(where)}</b>.\nPengumuman NEW STOCK ADD akan terkirim ke grup otomatis.")
        self._stock_checked = 0         # cek stok segera, tidak menunggu jadwal

    def cmd_info(self, chat_id, user, m, text):
        """/info <teks>  atau balas sebuah pesan dengan /info: siarkan informasi resmi ke semua pengguna bot (ada konfirmasi dulu)."""
        arg = text.split(None, 1)[1].strip() if len(text.split(None, 1)) > 1 else ""
        reply = m.get("reply_to_message")
        if reply:
            payload = ("copy", chat_id, reply["message_id"])
            preview = "📋 Pesan yang Anda balas akan disalin apa adanya ke semua pengguna."
        elif arg:
            payload = f"📢 <b>INFORMASI NUMBER ATENKA</b>\n\n{esc(arg)}"
            preview = payload
        else:
            return self.tg.send_message(
                chat_id,
                "📢 <b>Kirim informasi ke semua pengguna</b>\n\n"
                "• Ketik <code>/info isi pengumuman</code>\n"
                "• Atau kirim pesan (boleh pakai foto) ke bot ini, lalu <b>balas</b> pesan itu dengan <code>/info</code>\n\n"
                "Anda akan melihat konfirmasi dulu sebelum terkirim.")
        total = len(list(self.db.broadcast_users()))
        n_act = len(ops.active_chat_ids(self.db, time.time() - 7 * 86400))
        bid = hashlib.md5(f"{time.time()}{chat_id}".encode()).hexdigest()[:8]
        self.pending_bc = {k: v for k, v in self.pending_bc.items() if time.time() - v["t"] < 900}
        self.pending_bc[bid] = {"payload": payload, "uid": user["id"], "t": time.time()}
        self.tg.send_message(
            chat_id, f"{preview}\n\n— — —\nDikirim ke <b>{total}</b> pengguna. Kirim sekarang?",
            reply_markup={"inline_keyboard": [[
                btn(f"✅ Kirim ke {total} pengguna", GREEN, callback_data=f"bc:ok:{bid}"),
                btn("❌ Batal", RED, callback_data=f"bc:no:{bid}")],
                [btn(f"🎯 Hanya yang aktif 7 hari ({n_act})", BLUE, callback_data=f"bc:ak:{bid}")]]})

    def on_broadcast_choice(self, cq, chat_id, mid, user, rest):
        if user["id"] not in config.ADMIN_IDS and not is_owner(user["id"]):
            return self.tg.answer_callback(cq["id"], "Akses ditolak.", True)
        act, _, bid = rest.partition(":")
        item = self.pending_bc.pop(bid, None)
        if not item:
            return self.tg.answer_callback(cq["id"], "Konfirmasi kedaluwarsa. Ketik /info lagi.", True)
        if act not in ("ok", "ak"):
            self.tg.answer_callback(cq["id"], "Dibatalkan.")
            return self.safe_edit(chat_id, mid, "❌ Siaran dibatalkan.")
        self.tg.answer_callback(cq["id"], "Mengirim…")
        self.broadcast(item["payload"], None, report_to=chat_id, target="active7" if act == "ak" else "all")
        self.safe_edit(chat_id, mid, "📤 Siaran sedang dikirim" + (" ke pengguna aktif 7 hari" if act == "ak" else " ke semua pengguna") +
                       ". Anda akan diberi tahu saat selesai.")

    def cmd_range(self, chat_id):
        """/range: tampilkan range iVAS yang belum punya layanan, satu pesan per range, lengkap dengan tombol pilihan."""
        import ivas
        cur: dict = {}
        for p in self._ivas_instances():
            for r, (n, iso) in p.range_stats().items():
                c = cur.get(r, (0, iso))
                cur[r] = (c[0] + n, iso)
        todo = [(r, v) for r, v in cur.items() if not ivas.range_mapped(r)]
        if not todo:
            return self.tg.send_message(chat_id, "✅ Semua range iVAS sudah punya layanan." if cur else "Belum ada data range iVAS.")
        todo.sort(key=lambda x: -x[1][0])
        self.tg.send_message(chat_id, f"Ada {len(todo)} range tanpa layanan" + (" (10 teratas)" if len(todo) > 10 else "") + ":")
        for r, (n, iso) in todo[:10]:
            self.send_range_prompt(r, n, iso, chat_ids=[chat_id])

    def stock_post_multi(self, items: list, iso: str, added: int, private: bool = False) -> tuple[str, dict | None]:
        """Pengumuman stok untuk satu negara yang berlaku bagi beberapa layanan sekaligus (satu pesan, banyak tombol)."""
        if len(items) == 1:
            return self.stock_post(items[0][0], items[0][1], iso, added, private)
        names = " • ".join(n for _sv, n in items)
        text = (
            "<b>NEW STOCK ADD</b> 💥\n"
            f"{flag(iso)} | 📱 <b>{esc(names)} {self.fmt_count(added)} NUM</b>\n"
            f"💲 | RATE PER OTP {esc(self.rate_text(items[0][0], iso))}"
        )
        url = getattr(self.feed, "bot_url", "")
        if private:
            btns = [{"text": n, "callback_data": f"s:{sv}", "style": "success"} for sv, n in items]
        elif url:
            btns = [{"text": n, "url": url, "style": "success"} for _sv, n in items]
        else:
            return text, None
        return text, {"inline_keyboard": [btns[i:i + 2] for i in range(0, len(btns), 2)]}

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
        # layanan yang sudah dikenal: yang pernah punya stok DAN yang sudah terdaftar di pengaturan (LAYANAN_IVAS) sejak pengecekan lalu.
        # Layanan yang baru ditambahkan ke pengaturan hanya dicatat, supaya tidak mengumumkan seluruh stoknya sekaligus.
        cfg_old = self._range_meta("stock_cfg", None)
        cfg_now = []
        if self._ivas_instances():
            import ivas
            cfg_now = list(ivas._services())
        self.db.set_meta("stock_cfg", json.dumps(cfg_now))
        known = {k.split("|", 1)[0] for k in snap} | (set(cfg_old) if cfg_old is not None else set())
        news = []
        for (sv, iso), (name, total) in cur.items():
            if sv not in known:
                continue                                    # layanan baru ditambahkan: cukup dicatat, jangan umumkan seluruh stok
            added = total - snap.get(f"{sv}|{iso}", 0)
            if added >= config.STOCK_ANNOUNCE_MIN:
                news.append((added, sv, name, iso))
        # satu pengumuman per negara: layanan dengan jumlah tambahan sama digabung (tidak berisik)
        merged: dict = {}
        for added, sv, name, iso in news:
            merged.setdefault((iso, added, sv == "whatsapp"), []).append((sv, name))   # WhatsApp tetap pengumuman sendiri
        chats = config.STOCK_ANNOUNCE_IDS or None
        for (iso, added, _wa), items in sorted(merged.items(), key=lambda kv: -kv[0][1])[:10]:
            text, markup = self.stock_post_multi(items, iso, added)
            self.feed.post_text(text, markup, chats)
            if config.STOCK_ANNOUNCE_USERS:
                self.broadcast(*self.stock_post_multi(items, iso, added, private=True))

    # ---------------------------------------------------- siaran ke pengguna
    def touch(self, user_id, chat_id):
        """Catat pengguna yang pernah memakai bot (untuk siaran). Ditulis maks 1x per 5 menit per pengguna."""
        now = time.time()
        if now - self.seen.get(user_id, 0) < 300:
            return
        self.seen[user_id] = now
        self.db.touch_user(user_id, chat_id)

    def broadcast(self, text, markup: dict | None = None, report_to=None, target="all"):
        """Antrekan pesan ke semua pengguna (dikirim di thread sendiri dengan batas laju; tidak memblokir bot).
        text bisa berupa ("copy", from_chat_id, message_id) untuk menyalin pesan apa adanya (foto/teks berformat)."""
        with self.bstart:
            if not self.bthread:
                self.bthread = threading.Thread(target=self._broadcast_loop, daemon=True, name="broadcast")
                self.bthread.start()
        try:
            self.bq.put_nowait((text, markup, report_to, target))
        except queue.Full:
            log.warning("antrean siaran penuh, pesan dilewati")

    def _broadcast_loop(self):
        while not self.stop.is_set():
            try:
                text, markup, report_to, target = self.bq.get(timeout=1)
            except queue.Empty:
                continue
            try:
                self._broadcast_send(text, markup, report_to, target)
            except Exception:
                log.exception("siaran gagal")

    def _broadcast_send(self, text, markup: dict | None, report_to=None, target="all"):
        ok = bad = blocked = 0
        t_start = time.time()
        ids = list(ops.active_chat_ids(self.db, time.time() - 7 * 86400) if target == "active7" else self.db.broadcast_users())
        total = len(ids)
        for chat_id in ids:
            if config.ALLOWED_USER_IDS and chat_id not in config.ALLOWED_USER_IDS:
                continue
            for attempt in range(2):
                try:
                    if isinstance(text, tuple) and text[0] == "copy":
                        self.tg.call("copyMessage", chat_id=chat_id, from_chat_id=text[1], message_id=text[2])
                    else:
                        self.tg.send_message(chat_id, text, **({"reply_markup": markup} if markup else {}))
                    ok += 1
                    break
                except TgError as e:
                    if e.retry_after and attempt == 0:
                        time.sleep(min(e.retry_after, 30))
                        continue
                    if e.code in (400, 403):      # memblokir bot / akun dihapus / chat tidak ada
                        self.db.mark_blocked(chat_id)
                        blocked += 1
                    bad += 1
                    break
            time.sleep(config.BROADCAST_INTERVAL)
        log.info("siaran selesai: %d terkirim, %d gagal (%d terblokir)", ok, bad, blocked)
        if report_to:
            try:
                dur = int(time.time() - t_start)
                self.tg.send_message(report_to, f"✅ <b>Siaran selesai</b> ({'pengguna aktif 7 hari' if target == 'active7' else 'semua pengguna'})\n"
                                                f"Target: {total} • Terkirim: <b>{ok}</b> • Gagal: {bad}\n"
                                                f"Ditandai terblokir: {blocked} • Durasi: {dur // 60} mnt {dur % 60} dtk")
            except Exception:
                pass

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

    # ------------------------------------------- leaderboard: diagnosa & pemulihan
    def _referral_diag(self, active: str):
        """Catat ke Console file referral.db dan database OTP utama di folder sekitar, beserta jumlah OTP-nya.
        Hanya membaca; tidak mengubah data apa pun."""
        try:
            import sqlite3
            here = os.path.dirname(os.path.abspath(__file__))
            roots = {os.path.dirname(os.path.abspath(config.DB_PATH)), os.getcwd(), here, os.path.dirname(here)}
            act = os.path.realpath(active)
            files = {act, os.path.realpath(config.DB_PATH)}
            for root in roots:
                for dp, dns, fns in os.walk(root):
                    depth = dp[len(root):].count(os.sep)
                    dns[:] = [] if depth >= 2 else [d for d in dns if not d.startswith(".") and d not in ("__pycache__", "node_modules", "venv")]
                    files.update(os.path.realpath(os.path.join(dp, fn)) for fn in fns if fn.endswith(".db"))
                    if len(files) > 80:
                        break
            info = {}
            for p in files:
                try:
                    c = sqlite3.connect("file:" + quote(p) + "?mode=ro", uri=True, timeout=5)
                    tabs = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    if "otps" in tabs:
                        o, u = c.execute("SELECT COUNT(*), COUNT(DISTINCT uid) FROM otps").fetchone()
                        info[p] = ("referral", o, u)
                    elif "numbers" in tabs and "sessions" in tabs:
                        o, u = c.execute("SELECT COUNT(*), COUNT(DISTINCT s.user_id) FROM numbers n "
                                         "JOIN sessions s ON s.id = n.session_id WHERE n.otp IS NOT NULL").fetchone()
                        info[p] = ("utama", o, u)
                    c.close()
                except Exception:
                    continue
            for p in sorted(info, key=lambda q: (q != act, q)):
                kind, o, u = info[p]
                tanda = "▶ DIPAKAI " if p == act else "  "
                ket = "referral.db" if kind == "referral" else "database OTP utama"
                log.info("[leaderboard] %s%s: %s — %d OTP, %d pengguna", tanda, ket, p, o, u)
            act_n = info[act][1] if act in info and info[act][0] == "referral" else 0
            refs = [(v[1], p) for p, v in info.items() if v[0] == "referral" and p != act and v[1] >= 5 and v[1] > 2 * act_n]
            if refs:
                n, p = max(refs)
                log.warning("[leaderboard] ada referral.db lain yang lebih lengkap (%d OTP): %s — isi REFERRAL_DB_PATH di .env "
                            "dengan path absolut itu, lalu Stop dan Start.", n, p)
            mains = [(v[1], p) for p, v in info.items() if v[0] == "utama" and v[1] >= 5 and v[1] > 2 * act_n]
            if mains and not os.getenv("REFERRAL_RESTORE_FROM", "").strip():
                n, p = max(mains)
                log.warning("[leaderboard] database OTP utama memuat %d OTP, referral.db hanya %d. Untuk mengisi ulang, isi "
                            "REFERRAL_RESTORE_FROM di .env dengan path absolut %s, lalu Stop dan Start.", n, act_n, p)
        except Exception:
            log.exception("gagal memeriksa file leaderboard")

    def _restore_referral_from_env(self):
        """REFERRAL_RESTORE_FROM=/path/database_otp_lama: isi ulang leaderboard dari riwayat OTP di database itu.
        Aman dijalankan berulang (baris ganda diabaikan). REFERRAL_RESTORE_SINCE=YYYY-MM-DD membatasi tanggal awal."""
        src = os.getenv("REFERRAL_RESTORE_FROM", "").strip()
        if not src or not self.ref:
            return
        try:
            import sqlite3
            since = 0.0
            s_since = os.getenv("REFERRAL_RESTORE_SINCE", "").strip()
            if s_since:
                since = datetime.strptime(s_since, "%Y-%m-%d").replace(tzinfo=config.TIMEZONE).timestamp()
            c = sqlite3.connect("file:" + quote(os.path.realpath(src)) + "?mode=ro", uri=True, timeout=10)
            rows = c.execute(
                "SELECT n.id, s.user_id, COALESCE(n.otp_at, s.created_at), s.service FROM numbers n "
                "JOIN sessions s ON s.id = n.session_id WHERE n.otp IS NOT NULL AND COALESCE(n.otp_at, s.created_at) >= ?",
                (since,)).fetchall()
            c.close()
            with self.ref._lock:
                before = self.ref.c.execute("SELECT COUNT(*) FROM otps").fetchone()[0]
                self.ref.c.executemany(
                    "INSERT OR IGNORE INTO otps(num_id, uid, ts, service) VALUES(?,?,?,?)",
                    [(int(a), int(b), float(t), svc or "") for a, b, t, svc in rows])
                self.ref.c.commit()
                after = self.ref.c.execute("SELECT COUNT(*) FROM otps").fetchone()[0]
            log.info("[leaderboard] dipulihkan dari %s: %d OTP ditambahkan, total sekarang %d", src, after - before, after)
        except Exception:
            log.exception("gagal memulihkan leaderboard dari %s", src)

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
            if linked and is_owner(uid):   # owner: cek manual (kirim daftar nomor, maks 5000)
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

        last_edit = [0.0]

        def progress(done, total):
            if mid and (done >= total or time.time() - last_edit[0] >= 3):   # batasi edit (limit Telegram)
                last_edit[0] = time.time()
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
        if kind == "hp":   # tombol topik bantuan
            self.tg.answer_callback(cq["id"])
            if not self.help_on(user["id"]) or rest not in helpdesk.TOPICS:
                return
            if rest == "wachecker":   # buka langsung menu WA Checker, bukan cuma teks
                return self.wa_checker(chat_id, user)
            self.tg.send_message(chat_id, helpdesk.answer(rest, HELP_ADMIN_USERNAME), reply_markup=self.help_kb(rest))
            return
        if kind == "lb":   # tombol periode leaderboard
            self.tg.answer_callback(cq["id"])
            rest = "month" if rest == "week" else rest   # tombol lama (7 hari) → bulan ini
            if self.ref and rest in dict(self.LB_PERIODS):
                text, markup = self.lb_view(user["id"], rest)
                self.safe_edit(chat_id, mid, text, markup)
            return
        if kind == "wac":  # tombol WA Checker
            return self.wa_callback(cq)
        if kind == "rl":   # admin memilih cara mengirim rilis
            return self.on_release_choice(cq, chat_id, mid, user, rest)
        if kind == "rw":   # halaman riwayat OTP
            return self.on_history_page(cq, chat_id, mid, user, rest)
        if kind in ("wt", "wx"):   # "Kabari saya" saat stok habis
            return self.on_watch(cq, chat_id, mid, user, kind, rest)
        if kind == "bc":   # admin mengonfirmasi / membatalkan siaran /info
            return self.on_broadcast_choice(cq, chat_id, mid, user, rest)
        if kind == "rg":   # admin memilih layanan untuk range iVAS baru
            return self.on_range_choice(cq, chat_id, mid, user, rest)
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
                text, markup = self.services_view(user["id"])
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
        parts = text.split(None, 1)       # /start ref_<id>: catat referral (sebelum cek wajib-join), lalu lanjut seperti /start biasa
        if parts[0].split("@")[0] == "/start" and len(parts) > 1 and parts[1].strip().lower().startswith("ref_"):
            self.ref_join(user, parts[1].strip()[4:])
            text = "/start"
        if text.split()[0].split("@")[0] in ("/wa", "/wachecker") and is_owner(user.get("id")):
            self.awaiting_search.pop(user["id"], None)   # owner: WA Checker manual (maks 5000 nomor)
            return self.wa_checker(chat_id, user)
        cmd0 = text.split()[0].split("@")[0]
        if cmd0 in ("/tglogin", "/tgstatus", "/tglogout") and is_owner(user.get("id")):
            return self.cmd_tg(chat_id, user, m, cmd0)
        if self.awaiting_tg.get(user.get("id")) and is_owner(user.get("id")) and (not text.startswith("/") or text.split()[0].split("@")[0] == "/batal"):
            return self.tg_login_step(chat_id, user, m, text)
        if text.split()[0].split("@")[0] == "/diag" and user.get("id") in config.ADMIN_IDS:
            return self.cmd_diag(chat_id)
        if text.split()[0].split("@")[0] == "/rilis" and (user.get("id") in config.ADMIN_IDS or is_owner(user.get("id"))):
            return self.cmd_rilis(chat_id, user, text)
        if text.split()[0].split("@")[0] in ("/jadwal", "/jadwallist", "/jadwalbatal") and (user.get("id") in config.ADMIN_IDS or is_owner(user.get("id"))):
            return self.cmd_jadwal(chat_id, user, m, text)
        if text.split()[0].split("@")[0] in ("/pemantau", "/status") and (user.get("id") in config.ADMIN_IDS or is_owner(user.get("id"))):
            return self.cmd_pemantau(chat_id)
        if text.split()[0].split("@")[0] == "/crash" and is_owner(user.get("id")):
            return self.cmd_crash(chat_id)
        if text.split()[0].split("@")[0] == "/backup" and is_owner(user.get("id")):
            return self.cmd_backup(chat_id, text)
        if text.split()[0].split("@")[0] in ("/dashboard", "/statistik") and (user.get("id") in config.ADMIN_IDS or is_owner(user.get("id"))):
            return self.cmd_dashboard(chat_id)
        if text.split()[0].split("@")[0] in ("/info", "/siaran") and (user.get("id") in config.ADMIN_IDS or is_owner(user.get("id"))):
            return self.cmd_info(chat_id, user, m, text)
        if text.split()[0].split("@")[0] == "/range" and (user.get("id") in config.ADMIN_IDS or is_owner(user.get("id"))):
            return self.cmd_range(chat_id)
        if text.split()[0].split("@")[0] == "/guard" and user.get("id") in config.ADMIN_IDS:
            return self.cmd_guard(chat_id, text)
        if text.split("@")[0] == "/cekjoin":  # diagnosa; sengaja di luar gate
            return self.cmd_cekjoin(chat_id, user)
        if self.gate and self.send_gate(chat_id, user["id"]):  # belum join → tampilkan tombol JOIN
            return
        if text.strip() in ("📱 Mini App", "/app") or text.split("@")[0] == "/app":
            if WEBAPP_URL and self.webapp_allowed(user["id"]):
                return self.tg.send_message(chat_id, "Tekan tombol di bawah untuk membuka Mini App:",
                                            reply_markup={"inline_keyboard": [[{"text": "📱 Buka Mini App",
                                                                                 "web_app": {"url": WEBAPP_URL + "/"}}]]})
            return
        if text.split("@")[0] in ("/bantuan", "/help", "/panduan"):
            if self.help_on(user["id"]):
                return self.help_view(chat_id, user)
            return self.tg.send_message(chat_id, GUIDE_FULL, reply_markup=REPLY_KB)
        if text.split("@")[0] in ("/start", "/star", "/menu"):
            self.awaiting_search.pop(user["id"], None)
            return self.cmd_start(chat_id, user)
        if text.split()[0].split("@")[0] in ("/referral", "/ref"):
            return self.referral_view(chat_id, user)
        if text.split()[0].split("@")[0] == "/perawatan" and (user.get("id") in config.ADMIN_IDS or is_owner(user.get("id"))):
            return self.cmd_perawatan(chat_id, text)
        if text.split()[0].split("@")[0] == "/saldo":
            return self.cmd_saldo(chat_id, user)
        if text.split()[0].split("@")[0] == "/tarif" and is_owner(user.get("id")):
            return self.cmd_tarif(chat_id, text)
        if text.split()[0].split("@")[0] == "/saldouser" and is_owner(user.get("id")):
            return self.cmd_saldouser(chat_id, text)
        if text.split()[0].split("@")[0] in ("/riwayat", "/history"):
            return self.cmd_riwayat(chat_id, user)
        if text.split()[0].split("@")[0] in ("/kabari", "/pantau"):
            return self.cmd_kabari(chat_id, user)
        if text.split()[0].split("@")[0] in ("/leaderboard", "/top"):
            return self.leaderboard_view(chat_id, user)
        action = MENU.get(norm(text))
        if action == "help_view" and not self.help_on(user["id"]):
            action = None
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
        if self.help_on(user["id"]) and not text.startswith("/"):
            return self.help_free_text(chat_id, user, text)

    # ------------------------------------------- referral & leaderboard
    LB_PERIODS = (("day", "Hari ini"), ("month", "Bulan ini"), ("last", "Bulan lalu"), ("all", "Semua"))
    BULAN = ("Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus", "September", "Oktober", "November", "Desember")

    def _bot_link(self) -> str:
        url = getattr(self.feed, "bot_url", "") or config.BOT_URL or self._bot_url_cache
        if not url:
            try:
                url = "https://t.me/" + self.tg.call("getMe")["username"]
                self._bot_url_cache = url
            except Exception as e:
                log.warning("getMe gagal (link referral): %s", e)
        return url

    def ref_touch(self, u):
        """Catat nama pengguna (untuk leaderboard & referral). Maks 1x per 10 menit per pengguna."""
        if not self.ref or not u.get("id"):
            return
        now = time.time()
        if now - self.ref_seen.get(u["id"], 0) < 600:
            return
        self.ref_seen[u["id"]] = now
        self.ref.note_user(u["id"], u.get("first_name", ""), u.get("last_name", ""), u.get("username", ""))

    def ref_join(self, user, payload):
        """Pengguna baru menekan Start lewat link referral: catat, lalu beri tahu pengajaknya."""
        if not self.ref or not str(payload).isdigit() or not user.get("id"):
            return
        rid = int(payload)
        try:
            res = self.ref.bind(user["id"], rid)
        except Exception:
            log.exception("referral gagal dicatat")
            return
        if res == "ok":
            total, _active = self.ref.referral_stats(rid)
            try:
                self.tg.send_message(rid, f"🎉 <b>{esc(user.get('first_name') or 'Pengguna baru')}</b> bergabung lewat link referralmu.\n"
                                          f"Total referral: <b>{total}</b>")
            except Exception as e:  # pengajak memblokir bot / belum pernah chat → abaikan
                log.info("pemberitahuan referral ke %s gagal: %s", rid, e)

    def referral_view(self, chat_id, user):
        if not self.ref:
            return self.tg.send_message(chat_id, "Fitur referral belum aktif.")
        base = self._bot_link()
        if not base:
            return self.tg.send_message(chat_id, "Link bot belum tersedia, coba lagi sebentar.")
        link = f"{base}?start=ref_{user['id']}"
        total, active = self.ref.referral_stats(user["id"])
        text = (
            "🎁 <b>Referral Program</b>\n\n"
            f"Link kamu:\n<code>{esc(link)}</code>\n\n"
            f"👥 Pengguna yang kamu ajak: <b>{total}</b>\n"
            f"✅ Sudah pernah dapat OTP: <b>{active}</b>\n\n"
            "<i>Bagikan link ini. Orang baru yang menekan Start lewat linkmu tercatat sebagai referralmu.</i>"
        )
        kb = [[btn("📋 Salin Link", BLUE, copy_text={"text": link})],
              [btn("📤 Bagikan Link", BLUE, url="https://t.me/share/url?url=" + quote(link, safe="") + "&text=" + quote(SHARE_TEXT))],
              [btn("🏆 Leaderboard", GREEN, callback_data="lb:month")]]
        self.tg.send_message(chat_id, text, reply_markup={"inline_keyboard": kb})

    def _lb_range(self, period):
        """(awal, akhir, label, keterangan reset) untuk periode leaderboard, memakai zona waktu bot. Bulan ini/lalu reset tiap tanggal 1 pukul 00:00."""
        now = datetime.now(config.TIMEZONE)
        day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
        m0 = day0.replace(day=1)
        nxt = m0.replace(year=m0.year + 1, month=1) if m0.month == 12 else m0.replace(month=m0.month + 1)
        prev = m0.replace(year=m0.year - 1, month=12) if m0.month == 1 else m0.replace(month=m0.month - 1)
        tz = now.tzname() or ""
        if period == "day":
            return day0.timestamp(), None, "Hari ini", f"Reset tiap hari pukul 00:00 {tz}".strip()
        if period == "month":
            left = max(1, (nxt - now).days + 1)
            return (m0.timestamp(), None, f"Bulan ini ({self.BULAN[m0.month - 1]} {m0.year})",
                    f"Reset tanggal 1 pukul 00:00 {tz} • {left} hari lagi".strip())
        if period == "last":
            return prev.timestamp(), m0.timestamp(), f"Bulan lalu ({self.BULAN[prev.month - 1]} {prev.year})", "Peringkat akhir bulan lalu"
        return 0.0, None, "Semua waktu", "Total sejak fitur dipasang, tidak pernah direset"

    def lb_view(self, uid, period="month"):
        exclude = set() if LEADERBOARD_INCLUDE_ADMINS else (set(config.ADMIN_IDS) | set(OWNER_IDS))
        since, until, label, note = self._lb_range(period)
        rows = self.ref.ranking(since, exclude, until)
        lines = [f"🏆 <b>LEADERBOARD OTP</b> — {label}", f"<i>{esc(note)}</i>", ""]
        medals = ["🥇", "🥈", "🥉"]
        viewer_is_admin = self.is_admin_user(uid)   # admin: nama bisa diketuk → buka profil Telegram pengguna itu
        for i, (u, c) in enumerate(rows[:LEADERBOARD_SIZE]):
            label = esc(self.ref.name_of(u)[:20])
            if viewer_is_admin:
                label = f'<a href="tg://user?id={int(u)}">{label}</a>'
            lines.append(f"{medals[i] if i < 3 else str(i + 1) + '.'} {label} — {c} OTP")
        if not rows:
            lines.append("Belum ada OTP di periode ini." + (" Jadilah yang pertama!" if period != "last" else ""))
        me = next(((i + 1, c) for i, (u, c) in enumerate(rows) if u == uid), None)
        lines.append("")
        if uid in exclude:
            lines.append("ℹ️ Admin tidak ikut peringkat.")
        elif me:
            lines.append(f"Kamu: peringkat <b>#{me[0]}</b> • {me[1]} OTP")
        else:
            lines.append("Kamu belum punya OTP di periode ini.")
        lines.append("<i>Dihitung per nomor yang berhasil menerima OTP.</i>")
        btns = [btn(("✅ " if p == period else "") + name, BLUE if p == period else None, callback_data=f"lb:{p}")
                for p, name in self.LB_PERIODS]
        kb = [btns[:2], btns[2:]]
        if viewer_is_admin:   # admin: tombol profil per peringkat (selalu bisa diketuk, walau nama di teks tidak berwarna)
            prof = [btn(f"👤 {self.ref.name_of(u)[:16]}", url=f"tg://user?id={int(u)}") for u, _c in rows[:LEADERBOARD_SIZE]]
            prof_rows = [prof[i:i + 2] for i in range(0, len(prof), 2)]
            kb = prof_rows + kb
        return "\n".join(lines), {"inline_keyboard": kb}

    def leaderboard_view(self, chat_id, user):
        if not self.ref:
            return self.tg.send_message(chat_id, "Fitur leaderboard belum aktif.")
        text, markup = self.lb_view(user["id"], "month")
        self.tg.send_message(chat_id, text, reply_markup=markup)

    # ------------------------------------------- akun pengecek Telegram (owner)
    def cmd_tg(self, chat_id, user, m, cmd):
        t = tg_checker.get_tg()
        uid = user["id"]
        if cmd == "/tgstatus":
            return self.tg.send_message(chat_id, "📡 <b>Akun pengecek Telegram</b>\n" + t.status_text())
        if not t.installed() or not t.configured():
            return self.tg.send_message(chat_id, t.status_text())
        if cmd == "/tglogout":
            self.awaiting_tg.pop(uid, None)
            try:
                t.logout()
                return self.tg.send_message(chat_id, "✅ Akun pengecek Telegram sudah logout.")
            except tg_checker.TgError as e:
                return self.tg.send_message(chat_id, f"⚠️ {esc(e.message)}")
        # /tglogin
        if t.is_ready():
            return self.tg.send_message(chat_id, t.status_text() + "\nKetik /tglogout bila ingin mengganti akun.")
        self.awaiting_tg[uid] = "phone"
        self.tg.send_message(
            chat_id,
            "🔐 <b>Login akun pengecek Telegram</b>\n"
            "Pakai akun Telegram <b>khusus</b> (bukan akun utama) — akun ini bisa dibatasi Telegram bila terlalu banyak mengecek.\n\n"
            "Kirim nomor HP akun itu dengan kode negara, contoh: <code>+628123456789</code>\n"
            "Ketik /batal untuk membatalkan.")

    def tg_login_step(self, chat_id, user, m, text):
        t, uid = tg_checker.get_tg(), user["id"]
        step = self.awaiting_tg.get(uid)
        if text.strip().lower() in ("batal", "cancel", "/batal"):
            self.awaiting_tg.pop(uid, None)
            return self.tg.send_message(chat_id, "Login dibatalkan.")
        try:
            if step == "phone":
                t.start_login(text)
                self.awaiting_tg[uid] = "code"
                return self.tg.send_message(
                    chat_id,
                    "📨 Kode login dikirim ke aplikasi Telegram akun itu.\n"
                    "Kirim kodenya <b>dengan tanda strip</b> di antara angka, contoh <code>1-2-3-4-5</code>. "
                    "Kalau dikirim polos, Telegram bisa membatalkan kodenya.")
            if step == "code":
                r = t.submit_code(text)
                if r == "password":
                    self.awaiting_tg[uid] = "password"
                    return self.tg.send_message(chat_id, "🔑 Akun ini memakai sandi 2 langkah. Kirim sandinya (pesanmu akan saya hapus).")
                self.awaiting_tg.pop(uid, None)
                return self.tg.send_message(chat_id, "✅ Login berhasil. Get File Telegram admin sekarang disaring: hanya nomor terdaftar.")
            if step == "password":
                try:
                    self.tg.call("deleteMessage", chat_id=chat_id, message_id=m.get("message_id"))
                except Exception:
                    pass
                t.submit_password(text)
                self.awaiting_tg.pop(uid, None)
                return self.tg.send_message(chat_id, "✅ Login berhasil. Get File Telegram admin sekarang disaring: hanya nomor terdaftar.")
        except tg_checker.TgError as e:
            if step == "code" and e.code in ("bad_code",) and "kedaluwarsa" in e.message:
                self.awaiting_tg.pop(uid, None)
            elif step == "phone":
                self.awaiting_tg.pop(uid, None)
            return self.tg.send_message(chat_id, f"⚠️ {esc(e.message)}")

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
                self.ref_touch(src["from"])
            except Exception:
                log.exception("gagal mencatat nama pengguna (referral)")
        if msg and src.get("from") and (msg.get("chat") or {}).get("type", "private") == "private" \
                and not (config.ALLOWED_USER_IDS and src["from"]["id"] not in config.ALLOWED_USER_IDS):
            try:
                if self.maint_blocks(src["from"]["id"]):
                    return self.maint_reply(src, msg)
            except Exception:
                log.exception("cek perawatan gagal")
            try:
                self.ensure_fresh(src["from"]["id"], msg["chat"]["id"], (upd.get("message") or {}).get("text") or "")
            except Exception:
                log.exception("ensure_fresh gagal")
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
                if self.ref:
                    try:
                        self.ref.add_otp(s["user_id"], n["id"], s["service"])
                    except Exception:
                        log.exception("gagal mencatat OTP untuk leaderboard")
                earned = self.earn_for(s, n)
                if notify and config.OTP_NOTIFY and s["kind"] == "live":
                    self._notify_otp(s, n, str(otp), (n["otp_count"] or 0) + 1, earned)
                if self.feed:  # siarkan juga ke grup OTP (sekali per OTP baru)
                    self.feed.push(
                        {"service": s["service"], "country_iso": s["country"], "number": n["number"],
                         "code": otp, "text": self.provider.sms_text(n["ref"])}
                    )
        return changed

    def _notify_otp(self, s, n, otp: str, count: int, earned: int = 0):
        """Pesan baru (bernotifikasi) tiap OTP masuk; mengedit pesan sesi saja tidak membunyikan notifikasi."""
        try:
            self.tg.send_message(
                s["chat_id"],
                f"🔑 <b>Kode OTP layanan {esc(service_label(s['service']))}</b>{f' (kode ke-{count})' if count > 1 else ''}\n"
                f"{flag(s['country'])} <code>{esc(n['number'])}</code>"
                + (f"\n💰 <b>+{ops.fmt_usd(earned)}</b> masuk ke saldomu (/saldo)" if earned else ""),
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
                self._beat("watch")
                self.watch_once()
                self._beat("watch")
                self.post_traffic_if_due()
                self.check_new_ranges()
                self._beat("watch")
                self.health_check()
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

    def _provider_leaves(self):
        ps = getattr(self.provider, "providers", None) or [self.provider]
        out = []
        for p in ps:
            out += list(getattr(p, "accounts", [p]))
        return out

    def health_check(self):
        """Pemantau: beri peringatan ke owner/admin bila provider tidak bisa dihubungi atau tidak ada SMS masuk
        padahal ada yang menunggu. Peringatan diulang tiap HEALTH_REALERT_MINUTES; saat pulih dikirim kabar pulih."""
        now = time.time()
        if not HEALTH_ALERTS or now - self._health_at < 60:
            return
        self._health_at = now
        problems: dict[str, str] = {}
        leaves = self._provider_leaves()
        all_ok = True
        for p in leaves:
            base = getattr(p, "label", type(p).__name__)
            for attr, what in (("stats", ""), ("nstats", " (daftar nomor)")):
                st = getattr(p, attr, None)
                if st is None or not hasattr(st, "errs"):
                    continue
                if st.errs >= 3 and now - (st.ok_at or 0) > HEALTH_DOWN_SECONDS:
                    all_ok = False
                    problems[f"down:{base}{what}"] = (
                        f"🔴 <b>{esc(base)}{what}</b> tidak bisa dihubungi (terakhir OK: {Stats.ago(st.ok_at)}).\n"
                        f"Error: {esc((st.err or '-')[:120])}\n"
                        "Artinya: server provider sedang bermasalah, bukan bot. OTP dari akun ini tidak bisa masuk selama ini berlangsung. "
                        "Tidak perlu restart bot; tunggu sampai ada kabar pulih.")
        try:
            live, _files, waiting, h1, _h24 = self.db.diag_counts()
            newest = max([getattr(getattr(p, "stats", None), "newest", 0) or 0 for p in leaves] or [0])
            if all_ok and newest and waiting >= 3 and h1 == 0 and now - newest > HEALTH_SILENT_MINUTES * 60:
                problems["silent"] = (f"🟠 Tidak ada SMS baru di akun provider selama {int((now - newest) // 60)} menit, "
                                      f"padahal ada {waiting} nomor menunggu OTP dan 0 OTP masuk dalam 1 jam.\n"
                                      "Artinya: pengguna sudah meminta kode tetapi tidak ada SMS yang sampai ke akun provider "
                                      "(layanan/negara tertentu tidak menerima). Cek /pemantau atau /diag.")
        except Exception:
            log.exception("pemantau: cek SMS gagal")
        if all_ok:
            problems.update(self.low_stock_problems(now))
        else:
            problems.update(self._stock_problems)     # provider sedang bermasalah: jangan nilai stok, pertahankan status terakhir
        targets = set(OWNER_IDS) | set(config.ADMIN_IDS)

        def send(text):
            for t in targets:
                try:
                    self.tg.send_message(t, text)
                except Exception as e:
                    log.info("peringatan ke %s gagal: %s", t, e)

        for key, text in problems.items():
            last = self._health.get(key)
            if last is None or now - last[0] >= HEALTH_REALERT_MINUTES * 60:
                send("🩺 <b>PEMANTAU BOT</b>\n" + text)
                self._health[key] = (now, key.split(":", 1)[-1])
        recovered_down = False
        for key in [k for k in self._health if k not in problems]:
            _t, title = self._health.pop(key)
            send("✅ <b>Pulih:</b> " + self.recovery_text(key, title))
            recovered_down = recovered_down or key.startswith("down:")
        if recovered_down and not any(k.startswith("down:") for k in problems):
            self.outage_notify_users()

    def outage_note(self, user_id, chat_id, force=False):
        """Catat pengguna yang gagal minta nomor saat provider sedang down, supaya dikabari ketika pulih."""
        if not OUTAGE_NOTIFY:
            return
        try:
            if force or any(k.startswith("down:") for k in getattr(self, "_health", {})):
                ops.outage_add(self.db, user_id, chat_id)
        except Exception:
            log.exception("outage_note")

    def outage_notify_users(self):
        if not OUTAGE_NOTIFY or self.maint_active():
            return
        waiters = ops.outage_take(self.db)
        if not waiters:
            return

        def run():
            ok = 0
            for uid, chat in waiters:
                try:
                    self.tg.send_message(chat, "✅ <b>Layanan sudah normal lagi.</b> Silakan coba ambil nomor kembali.", reply_markup=self.kb_for(uid))
                    ok += 1
                except Exception as e:
                    log.info("kabar pulih ke %s gagal: %s", chat, e)
                time.sleep(config.BROADCAST_INTERVAL)
            log.info("[pulih] %d dari %d pengguna dikabari", ok, len(waiters))
            for oid in sorted(set(OWNER_IDS)):
                try:
                    self.tg.send_message(oid, f"📣 {ok} pengguna yang sempat gagal saat gangguan sudah dikabari bahwa layanan pulih.")
                except Exception:
                    pass
        threading.Thread(target=run, daemon=True, name="outage-notify").start()

    @staticmethod
    def recovery_text(key: str, title: str) -> str:
        if key == "silent":
            return ("kondisi sudah normal lagi (SMS mulai masuk, atau jumlah yang menunggu sudah sedikit). "
                    "Ini bukan berarti OTP tertentu sudah terkirim.")
        if key.startswith("stock:"):
            return f"stok {esc(title)} sudah cukup lagi."
        return f"{esc(title)} sudah bisa dihubungi lagi."

    def low_stock_problems(self, now: float) -> dict:
        """Cek nomor bebas per layanan (tiap LOW_STOCK_CHECK_SECONDS). Hasil terakhir disimpan di antara pengecekan."""
        if not LOW_STOCK_ALERT or now - self._stock_at < LOW_STOCK_CHECK_SECONDS:
            return self._stock_problems
        self._stock_at = now
        found: dict[str, str] = {}
        try:
            for sv in self.provider.services():
                cs = self.visible_countries(sv.code)
                total = sum(c.stock for c in cs)
                if total < LOW_STOCK_MIN:
                    found[f"stock:{sv.name}"] = (f"📉 Stok <b>{esc(sv.name)}</b> menipis: {total} nomor bebas di {len(cs)} negara "
                                                 f"(batas {LOW_STOCK_MIN}).\nArtinya: pengguna akan cepat kehabisan nomor. Tambah stok di panel provider.")
            self._stock_problems = found
        except Exception:
            log.exception("pemantau: cek stok gagal")       # gagal cek: pertahankan status lama
        return self._stock_problems

    def cmd_pemantau(self, chat_id):
        """Status pemantau saat ini: provider, SMS, OTP, stok, peringatan aktif, dengan kesimpulan di atas."""
        now = time.time()
        lines, bad = [], []
        for p in self._provider_leaves():
            base = getattr(p, "label", type(p).__name__)
            for attr, what in (("stats", ""), ("nstats", " (daftar nomor)")):
                st = getattr(p, attr, None)
                if st is None or not hasattr(st, "errs"):
                    continue
                if not st.ok_at and not st.total_err:
                    continue
                down = st.errs >= 3 and now - (st.ok_at or 0) > HEALTH_DOWN_SECONDS
                if down:
                    bad.append(f"{base}{what} tidak bisa dihubungi")
                lines.append(f"{'🔴' if down else '🟢'} {esc(base)}{what}: " +
                             (f"gagal, error {st.errs}x berturut-turut, terakhir OK {Stats.ago(st.ok_at)}" if down
                              else f"OK {Stats.ago(st.ok_at)}") +
                             (f" • SMS terbaru {Stats.ago(st.newest)}" if st.newest and not what else ""))
        try:
            live, files, waiting, h1, h24 = self.db.diag_counts()
        except Exception:
            live = files = waiting = h1 = h24 = 0
        silent = "silent" in self._health
        if silent:
            bad.append("tidak ada SMS masuk padahal ada yang menunggu")
        self._stock_at = 0.0                                   # paksa cek stok baru
        low = self.low_stock_problems(now) if LOW_STOCK_ALERT else {}
        bad += [k.split(":", 1)[1] + " stok menipis" for k in low]
        head = "✅ <b>PEMANTAU: semua normal</b>" if not bad else "⚠️ <b>PEMANTAU: ada yang perlu dicek</b>"
        if self.maint_active():
            head = "🔧 <b>MODE PERAWATAN AKTIF</b> (pengguna biasa diblokir, /perawatan off untuk mematikan)\n" + head
        out = [head] + [f"• {esc(b)}" for b in bad] + ["", "<b>Provider</b>"] + (lines or ["(belum ada data)"])
        out += ["", "<b>Aktivitas</b>",
                f"Nomor menunggu OTP: {waiting} • sesi aktif: {live} Get Number, {files} Get File",
                f"OTP masuk: {h1} (1 jam), {h24} (24 jam)"]
        if LOW_STOCK_ALERT:
            out += ["", f"<b>Stok</b> (peringatan di bawah {LOW_STOCK_MIN})"] + (self.stock_lines() or ["(tidak ada data stok)"])
        out.append("\n<i>Detail teknis: /diag • ringkasan hari ini: /dashboard</i>")
        self.tg.send_message(chat_id, "\n".join(out))

    # ------------------------------------------------ dashboard owner
    def stock_lines(self) -> list:
        out = []
        try:
            for sv in self.provider.services():
                cs = self.visible_countries(sv.code)
                out.append(f"{esc(sv.name)}: {sum(c.stock for c in cs)} nomor bebas di {len(cs)} negara")
        except Exception:
            log.exception("stock_lines")
        return out

    def dashboard_text(self, title="DASHBOARD OWNER") -> str:
        st = ops.dashboard_stats(self.db, tz=config.TIMEZONE)
        return ops.format_dashboard(st, esc=esc, name_of=lambda _s, c: f"{flag(c)} {name_of_iso(c) or c}",
                                    stock_lines=self.stock_lines(), title=title, now=datetime.now(config.TIMEZONE))

    def cmd_dashboard(self, chat_id):
        try:
            self.tg.send_message(chat_id, self.dashboard_text())
        except Exception as e:
            log.exception("dashboard gagal")
            self.tg.send_message(chat_id, f"⚠️ Dashboard gagal dibuat: {esc(e)}")

    def webapp_admin(self, user, body) -> dict:
        """Data dashboard untuk panel admin di Mini App. Hanya admin/owner."""
        if not self.is_admin_user(int(user["id"])):
            return {"ok": False, "error": "Hanya untuk admin."}
        st = ops.dashboard_stats(self.db, tz=config.TIMEZONE)
        hours = [st["by_hour"].get(h, 0) for h in range(24)]
        return {"ok": True, "stats": {
            **{k: v for k, v in st.items() if k not in ("top_countries", "top_services", "by_hour")},
            "top_countries": [{"name": f"{flag(c)} {name_of_iso(c) or c}", "n": n} for c, n in st["top_countries"]],
            "top_services": [{"name": str(sv), "n": n} for sv, n in st["top_services"]],
            "hours": hours, "hour_now": datetime.now(config.TIMEZONE).hour,
            "success_rate": ops.pct_text(st["sessions_ok_today"], st["sessions_today"]),
            "stock": self.stock_lines()}}

    # ------------------------------------------------ cadangan database
    def backup_dir(self) -> str:
        return BACKUP_DIR or os.path.join(os.path.dirname(os.path.abspath(config.DB_PATH)), "backup")

    def backup_paths(self) -> list:
        return [os.path.abspath(config.DB_PATH), self._ref_path]

    def backup_now(self, send_to=None):
        """Buat cadangan database sekarang (zip berisi bot.db dan referral.db). send_to = chat_id tujuan kirim file, atau None."""
        path = ops.make_backup(self.backup_paths(), self.backup_dir(), BACKUP_KEEP)
        if path:
            self.db.set_meta("backup_at", time.time())
            log.info("[cadangan] dibuat: %s (%.0f KB)", path, os.path.getsize(path) / 1024)
            if send_to is not None:
                self.backup_send(path, [send_to])
        return path

    def backup_send(self, path, chat_ids=None):
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            return False
        if len(data) > 49 * 1024 * 1024:
            log.warning("[cadangan] %s terlalu besar untuk dikirim lewat Telegram (%d MB); hanya disimpan di server", path, len(data) // 1048576)
            return False
        sent = False
        for oid in (chat_ids or sorted(OWNER_IDS)):
            try:
                self.tg.send_document(oid, os.path.basename(path), data,
                                      caption="💾 Cadangan database bot (bot.db dan referral.db). Simpan file ini di tempat aman, jangan dibagikan.")
                sent = True
            except Exception as e:
                log.info("[cadangan] kirim ke %s gagal: %s", oid, e)
        if sent and not chat_ids:
            self.db.set_meta("backup_sent_at", time.time())
        return sent

    def cmd_backup(self, chat_id, text):
        """/backup = buat cadangan sekarang dan kirim ke chat ini. /backup daftar = lihat cadangan yang tersimpan di server."""
        arg = (text.split(None, 1)[1].strip().lower() if len(text.split(None, 1)) > 1 else "")
        if arg in ("daftar", "list"):
            files = ops.list_backups(self.backup_dir())
            if not files:
                return self.tg.send_message(chat_id, "Belum ada cadangan di server.")
            return self.tg.send_message(chat_id, "💾 <b>Cadangan di server</b> (" + str(len(files)) + " file)\n" +
                                        "\n".join("• " + esc(f) for f in reversed(files[-8:])) + f"\n\nFolder: <code>{esc(self.backup_dir())}</code>")
        self.tg.send_message(chat_id, "⏳ Membuat cadangan…")
        try:
            path = self.backup_now(send_to=chat_id)
        except Exception as e:
            log.exception("[cadangan] gagal")
            return self.tg.send_message(chat_id, f"⚠️ Cadangan gagal: {esc(e)}")
        if not path:
            return self.tg.send_message(chat_id, "⚠️ Tidak ada database yang bisa dicadangkan.")
        self.tg.send_message(chat_id, f"✅ Cadangan dibuat dan disimpan di server: <code>{esc(path)}</code>")

    # ---- siaran terjadwal
    def cmd_jadwal(self, chat_id, user, m, text):
        """/jadwal <jam> [aktif] <isi>  |  balas pesan dengan /jadwal <jam> [aktif]  |  /jadwallist  |  /jadwalbatal <nomor>"""
        cmd = text.split()[0].split("@")[0]
        if cmd == "/jadwallist":
            items = ops.load_schedule(self.db)
            if not items:
                return self.tg.send_message(chat_id, "Tidak ada siaran terjadwal.")
            rows = []
            for it in sorted(items, key=lambda i: i.get("at", 0)):
                when = datetime.fromtimestamp(it["at"], config.TIMEZONE).strftime("%d/%m %H:%M")
                pv = "(pesan yang dibalas)" if isinstance(it["payload"], list) else esc(str(it["payload"]).replace("📢 <b>INFORMASI NUMBER ATENKA</b>\n\n", "")[:60])
                rows.append(f"#{it['id']} • {when} • {'aktif 7 hari' if it.get('target') == 'active7' else 'semua'} • {pv}")
            return self.tg.send_message(chat_id, "🗓 <b>Siaran terjadwal</b>\n" + "\n".join(rows) + "\n\nBatalkan: <code>/jadwalbatal nomor</code>")
        if cmd == "/jadwalbatal":
            arg = text.split(None, 1)[1].strip().lstrip("#") if len(text.split(None, 1)) > 1 else ""
            if not arg.isdigit():
                return self.tg.send_message(chat_id, "Format: <code>/jadwalbatal nomor</code> (lihat nomor di /jadwallist)")
            ok = ops.cancel_schedule(self.db, int(arg))
            return self.tg.send_message(chat_id, "✅ Jadwal dibatalkan." if ok else "Nomor jadwal tidak ditemukan.")
        body = text.split(None, 1)[1].strip() if len(text.split(None, 1)) > 1 else ""
        mt = re.match(r"^(\d{1,2}[/-]\d{1,2}\s+\d{1,2}[:.]\d{2}|\d{1,2}[:.]\d{2})\s*(.*)$", body, re.S)
        usage = ("🗓 <b>Jadwalkan siaran</b>\n\n"
                 "• <code>/jadwal 20:30 isi pengumuman</code>\n"
                 "• <code>/jadwal 25/12 09:00 isi pengumuman</code>\n"
                 "• Tambahkan kata <code>aktif</code> sebelum isi untuk mengirim hanya ke pengguna aktif 7 hari: <code>/jadwal 20:30 aktif isi</code>\n"
                 "• Atau balas pesan (boleh pakai foto) dengan <code>/jadwal 20:30</code>\n\n"
                 "Lihat daftar: /jadwallist • Batalkan: <code>/jadwalbatal nomor</code>")
        if not mt:
            return self.tg.send_message(chat_id, usage)
        when = ops.parse_clock(mt.group(1), config.TIMEZONE)
        if when is None:
            return self.tg.send_message(chat_id, "⚠️ Jam tidak valid.\n\n" + usage)
        rest = mt.group(2).strip()
        target = "all"
        ma = re.match(r"^aktif\b\s*(.*)$", rest, re.S | re.I)
        if ma:
            target, rest = "active7", ma.group(1).strip()
        reply = m.get("reply_to_message")
        if reply:
            payload = ["copy", chat_id, reply["message_id"]]
        elif rest:
            payload = f"📢 <b>INFORMASI NUMBER ATENKA</b>\n\n{esc(rest)}"
        else:
            return self.tg.send_message(chat_id, "⚠️ Isi pengumuman kosong.\n\n" + usage)
        sid = ops.add_schedule(self.db, when, payload, target, chat_id)
        n = len(ops.active_chat_ids(self.db, time.time() - 7 * 86400)) if target == "active7" else len(list(self.db.broadcast_users()))
        self.tg.send_message(chat_id, f"✅ Siaran #{sid} dijadwalkan {datetime.fromtimestamp(when, config.TIMEZONE):%d/%m/%Y %H:%M} "
                                      f"({config.TIMEZONE}) ke ±{n} pengguna ({'aktif 7 hari' if target == 'active7' else 'semua'}).\n"
                                      f"Batalkan dengan <code>/jadwalbatal {sid}</code>.")

    def run_scheduled(self, it):
        payload = it.get("payload")
        if isinstance(payload, list) and payload and payload[0] == "copy":
            payload = tuple(payload)
        log.info("[jadwal] mengirim siaran #%s (target %s)", it.get("id"), it.get("target"))
        self.broadcast(payload, None, report_to=it.get("chat"), target=it.get("target", "all"))

    def _beat(self, name):
        """Denyut untuk penjaga (keeper.py): tanda bahwa loop ini masih bergerak. Dibatasi maks 1x per 5 detik."""
        d = os.getenv("KEEPER_HEARTBEAT_DIR")
        if not d:
            return
        now = time.time()
        beats = self.__dict__.setdefault("_beat_at", {})
        if now - beats.get(name, 0) < 5:
            return
        beats[name] = now
        try:
            with open(os.path.join(d, f"hb_{name}"), "w") as f:
                f.write(str(now))
        except OSError:
            pass

    def cmd_crash(self, chat_id):
        """/crash (owner): catatan terakhir saat bot mati atau macet, dicatat oleh penjaga."""
        path = os.getenv("KEEPER_CRASH_LOG") or os.path.join(os.getcwd(), "crash-log.txt")
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                data = f.read()
        except OSError:
            return self.tg.send_message(chat_id, "✅ Belum ada catatan bot mati atau macet.")
        blocks = [b for b in data.split("=== ") if b.strip()]
        if not blocks:
            return self.tg.send_message(chat_id, "✅ Belum ada catatan bot mati atau macet.")
        last = "=== " + blocks[-1].strip()
        head, _, rest = last.partition("\n")
        lines = rest.splitlines()[-25:]
        text = (f"🧯 <b>Catatan terakhir</b> ({len(blocks)} kejadian tersimpan)\n<code>{esc(head)}</code>\n\n"
                f"<pre>{esc(chr(10).join(lines))[-2800:]}</pre>\n<i>File lengkap: {esc(path)}</i>")
        self.tg.send_message(chat_id, text)

    def ops_loop(self):
        self.stop.wait(90)           # beri waktu bot selesai start
        while not self.stop.wait(60):
            try:
                self.ops_tick()
            except Exception:
                log.exception("ops_tick")

    def ops_tick(self):
        now = time.time()
        if BACKUP_ENABLED:
            last = float(self.db.get_meta("backup_at", 0) or 0)
            if now - last >= BACKUP_EVERY_HOURS * 3600:
                path = self.backup_now()
                sent = float(self.db.get_meta("backup_sent_at", 0) or 0)
                if path and BACKUP_SEND_OWNER and now - sent >= BACKUP_SEND_EVERY_HOURS * 3600:
                    self.backup_send(path)
        for it in ops.pop_due(self.db, now):
            late = now - float(it.get("at", now))
            if late > SCHEDULE_MAX_LATE_MINUTES * 60:      # bot sempat mati lama: jangan kirim pengumuman basi
                log.warning("[jadwal] siaran #%s dilewati (terlambat %d mnt)", it.get("id"), late // 60)
                if it.get("chat"):
                    try:
                        self.tg.send_message(it["chat"], f"⚠️ Siaran terjadwal #{it.get('id')} tidak dikirim karena terlambat {int(late // 60)} menit "
                                                         "(bot sempat mati). Jadwalkan ulang dengan /jadwal.")
                    except Exception:
                        pass
                continue
            try:
                self.run_scheduled(it)
            except Exception:
                log.exception("[jadwal] gagal mengirim #%s", it.get("id"))
        self.abuse.forget_old(now)
        try:
            st = self.maint_state()
            if st:
                if st.get("until") and now >= st["until"]:
                    self.maint_end()
                elif not st.get("until") and now - (st.get("remind") or 0) >= MAINT_REMIND_HOURS * 3600:
                    st["remind"] = now
                    self.maint_set(st)
                    for oid in sorted(set(OWNER_IDS)):
                        self.tg.send_message(oid, f"🔧 Mode perawatan masih <b>aktif</b> sejak {datetime.fromtimestamp(st.get('since') or now, config.TIMEZONE):%d/%m %H:%M} WIB. "
                                                  "Pengguna belum bisa memakai bot. Matikan dengan <code>/perawatan off</code>.")
        except Exception:
            log.exception("ops_tick perawatan")
        try:
            self.watch_tick(now)
        except Exception:
            log.exception("watch_tick")
        try:
            self.expiry_remind_tick(now)
        except Exception:
            log.exception("expiry_remind_tick")
        if DAILY_SUMMARY:
            dt = datetime.now(config.TIMEZONE)
            key = dt.strftime("%Y-%m-%d")
            if dt.hour >= DAILY_SUMMARY_HOUR and self.db.get_meta("daily_sent", "") != key:
                self.db.set_meta("daily_sent", key)
                text = self.dashboard_text("RINGKASAN HARIAN")
                for oid in sorted(OWNER_IDS):
                    try:
                        self.tg.send_message(oid, text)
                    except Exception as e:
                        log.info("ringkasan harian ke %s gagal: %s", oid, e)

    def expiry_remind_tick(self, now):
        """Sekali per sesi: 'nomormu habis sebentar lagi' + tombol ganti nomor, hanya bila belum ada OTP masuk."""
        if not REMIND_EXPIRE_ENABLED or self.maint_active():
            return
        ops.remind_prune(self.db, now - 3 * 86400)
        for sid, uid, chat_id, service, country, left, n in ops.remind_due(self.db, now, REMIND_EXPIRE_MINUTES * 60):
            ops.remind_mark(self.db, sid, now)         # tandai dulu: gagal kirim tidak diulang tiap menit
            mins = max(1, int(round(left / 60)))
            try:
                cname = self.country_name(service, country)
            except Exception:
                cname = country
            text = (f"⏰ Nomor {flag(country)} <b>{esc(cname)}</b> habis sekitar <b>{mins} menit</b> lagi "
                    f"dan {n} nomor belum menerima OTP.\nMau ganti nomor sekarang?")
            markup = {"inline_keyboard": [[btn("🔄 Ganti nomor", RED, callback_data=f"cn:{sid}")]]}
            try:
                self.tg.send_message(chat_id, text, reply_markup=markup)
            except TgError as e:
                log.info("pengingat ke %s gagal: %s", uid, e)
                if e.code in (403,):
                    try:
                        self.db.mark_blocked(uid)
                    except Exception:
                        pass

    def abuse_notify(self, uid, n):
        text = (f"⚠️ <b>PEMBATAS PERMINTAAN</b>\nPengguna <a href=\"tg://user?id={uid}\">{uid}</a> meminta nomor {n} kali "
                f"dalam {ABUSE_WINDOW_SECONDS / 60:g} menit, ditahan {ABUSE_COOLDOWN_SECONDS / 60:g} menit.")
        for oid in sorted(set(OWNER_IDS) | set(config.ADMIN_IDS)):
            try:
                self.tg.send_message(oid, text)
            except Exception as e:
                log.info("peringatan ke %s gagal: %s", oid, e)

    def ttl_sweep(self):
        """Hapus pesan yang jadwalnya sudah tiba (file pengguna biasa setelah sesi habis)."""
        for rid, chat_id, mid in self.ttl.due(time.time()):
            try:
                self.tg.call("deleteMessage", chat_id=chat_id, message_id=mid)
                self.ttl.done(rid)
            except TgError as e:
                if e.code == 429 or (e.code or 0) >= 500:     # sementara → coba lagi
                    self.ttl.fail(rid)
                else:                                         # sudah terhapus / tidak bisa dihapus → selesai
                    self.ttl.done(rid)
            except Exception:
                self.ttl.fail(rid)

    def ttl_loop(self):
        while not self.stop.wait(15):
            try:
                self.ttl_sweep()
            except Exception:
                log.exception("ttl_sweep gagal")

    def run(self):
        threading.Thread(target=self.watch_loop, daemon=True).start()
        if self.ttl:
            threading.Thread(target=self.ttl_loop, daemon=True, name="ttl").start()
        threading.Thread(target=self.ops_loop, daemon=True, name="ops").start()
        if WEBAPP_URL:
            threading.Thread(target=self.start_webapp, daemon=True, name="webapp-start").start()
        offset, backoff = 0, 1
        log.info("Bot berjalan (provider=%s, %d pekerja paralel)", config.PROVIDER, config.WORKERS)
        while True:
            try:
                self._beat("poll")
                for upd in self.tg.get_updates(offset):
                    offset = upd["update_id"] + 1
                    self.dispatch(upd)
                self._beat("poll")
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
                 {"command": "referral", "description": "Referral: ajak teman lewat link"},
                 {"command": "leaderboard", "description": "Peringkat OTP terbanyak"},
                 {"command": "saldo", "description": "Saldo bayaran OTP kamu"},
                 {"command": "riwayat", "description": "Riwayat kode OTP kamu"},
                 {"command": "kabari", "description": "Pantauan stok: dikabari saat stok ada"},
                 {"command": "cekjoin", "description": "Cek status join grup & channel"}]
    admin_cmds = user_cmds + [{"command": "wa", "description": "WA Checker manual, maks 5000 nomor (owner)"},
                              {"command": "tgstatus", "description": "Status akun pengecek Telegram (owner)"},
                              {"command": "info", "description": "Kirim informasi resmi ke semua pengguna (admin)"},
                              {"command": "diag", "description": "Diagnosa bot (admin)"},
                              {"command": "dashboard", "description": "Statistik ringkas hari ini (admin)"},
                              {"command": "rilis", "description": "Umumkan fitur baru + perbarui menu pengguna (admin)"},
                              {"command": "jadwal", "description": "Jadwalkan siaran (admin)"},
                              {"command": "pemantau", "description": "Status provider, stok, dan OTP (admin)"},
                              {"command": "perawatan", "description": "Mode perawatan: on/off (admin)"},
                              {"command": "tarif", "description": "Atur bayaran per OTP (owner)"},
                              {"command": "crash", "description": "Catatan terakhir bot mati/macet (owner)"},
                              {"command": "backup", "description": "Cadangkan database sekarang (owner)"},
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


def merge_users_from_env():
    """MERGE_USERS_FROM=/path/database_lain: tambahkan pengguna dari database itu yang belum ada di database utama.
    Pengguna yang sudah ada di database utama tidak diubah. Sebelum menulis, database utama dicadangkan dulu.
    Aman dijalankan berulang: pengguna yang sudah digabung tidak ditambahkan lagi."""
    src = os.getenv("MERGE_USERS_FROM", "").strip()
    if not src:
        return
    try:
        import sqlite3
        dst = os.path.realpath(config.DB_PATH)
        src_real = os.path.realpath(src)
        if src_real == dst:
            log.warning("[gabung] MERGE_USERS_FROM sama dengan database utama, dilewati")
            return
        if not os.path.exists(src_real):
            log.warning("[gabung] file tidak ditemukan: %s", src_real)
            return
        sc = sqlite3.connect("file:" + quote(src_real) + "?mode=ro", uri=True, timeout=10)
        rows = sc.execute("SELECT user_id, chat_id, first_seen, last_seen, blocked FROM users").fetchall()
        sc.close()
        con = sqlite3.connect(dst, timeout=30)
        try:
            if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='users'").fetchone():
                log.warning("[gabung] database utama belum punya tabel users, dilewati")
                return
            have = {r[0] for r in con.execute("SELECT user_id FROM users")}
            new = [r for r in rows if r[0] not in have]
            if not new:
                log.info("[gabung] tidak ada pengguna baru dari %s", src_real)
                return
            bk_path = f"{dst}.sebelum-gabung-{int(time.time())}.bak"
            bk = sqlite3.connect(bk_path)
            con.backup(bk)
            bk.close()
            with con:
                con.executemany(
                    "INSERT OR IGNORE INTO users(user_id, chat_id, first_seen, last_seen, blocked) VALUES(?,?,?,?,?)", new)
            total = con.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            log.info("[gabung] %d pengguna ditambahkan dari %s, total sekarang %d (cadangan: %s)",
                     len(new), src_real, total, bk_path)
        finally:
            con.close()
    except Exception:
        log.exception("[gabung] gagal menggabung pengguna dari %s", src)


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
    merge_users_from_env()
    Bot(tg, DB(config.DB_PATH), make_provider(), feed, gate).run()


if __name__ == "__main__":
    main()
