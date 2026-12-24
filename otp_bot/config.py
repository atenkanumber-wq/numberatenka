"""Konfigurasi bot — dibaca dari environment / file .env"""
import os
import re
from zoneinfo import ZoneInfo

ENV_FILE = ""  # path file .env yang berhasil dimuat (untuk diagnosa)
try:
    from dotenv import find_dotenv, load_dotenv

    ENV_FILE = find_dotenv()
    load_dotenv(ENV_FILE or None)
except ImportError:  # python-dotenv opsional
    pass


def _int_list(value: str) -> set[int]:
    return {int(x) for x in value.replace(" ", "").split(",") if x}


BOT_TOKEN = os.getenv("BOT_TOKEN", "")
TELEGRAM_API_BASE = os.getenv("TELEGRAM_API_BASE", "https://api.telegram.org")

# Provider nomor: "mock" (demo), "zenex" (Zenex Network), "ivas" (iVAS SMS), atau gabungan dipisah koma
# (urutan = prioritas pengambilan nomor), mis. PROVIDER=ivas,zenex
PROVIDER = os.getenv("PROVIDER", "mock")

ZENEX_API_KEY = os.getenv("ZENEX_API_KEY", "")
# Akun Zenex tambahan (opsional): ZENEX_API_KEY_2 .. ZENEX_API_KEY_5, atau ZENEX_API_KEYS=key2,key3 (pisah koma).
# Semua akun dipakai bergantian; bila satu akun error/limit, otomatis pindah ke akun lain.
ZENEX_API_KEYS = [k for k in dict.fromkeys(
    [ZENEX_API_KEY]
    + [v.strip() for v in os.getenv("ZENEX_API_KEYS", "").split(",")]
    + [os.getenv(f"ZENEX_API_KEY_{i}", "").strip() for i in range(2, 6)]
) if k]
ZENEX_API_BASE = os.getenv("ZENEX_API_BASE", "https://api.zenexnetwork.com")
ZENEX_WEB_BASE = os.getenv("ZENEX_WEB_BASE", "https://www.zenexnetwork.com")

# iVAS SMS (Developer API v1). Key dibuat di portal iVAS → Developer API; hanya tampil sekali.
IVAS_API_KEY = os.getenv("IVAS_API_KEY", "")
# Akun iVAS tambahan (opsional): IVAS_API_KEY_2 .. IVAS_API_KEY_5, atau IVAS_API_KEYS=key2,key3 (pisah koma).
# Tiap akun punya nomor & batas 10 permintaan/menit sendiri; stoknya DIJUMLAHKAN dan nomor diambil dari akun yang punya stok bebas.
IVAS_API_KEYS = [k for k in dict.fromkeys(
    [IVAS_API_KEY]
    + [v.strip() for v in os.getenv("IVAS_API_KEYS", "").split(",")]
    + [os.getenv(f"IVAS_API_KEY_{i}", "").strip() for i in range(2, 6)]
) if k]
IVAS_API_BASE = os.getenv("IVAS_API_BASE", "https://www.ivasms.com/api/v1")
# Nomor iVAS tidak terikat layanan: layanan yang menampilkan stok iVAS (kode huruf kecil, pisah koma)
IVAS_SERVICES = [re.sub(r"[^a-z0-9]", "", x.lower()) for x in os.getenv("IVAS_SERVICES", "whatsapp").split(",") if x.strip()]
# Batas iVAS: 10 permintaan/menit untuk seluruh akun → jeda minimum antar permintaan (detik, jangan < 6.5)
IVAS_MIN_GAP = max(6.5, float(os.getenv("IVAS_MIN_GAP", "7")))
IVAS_NUMBERS_TTL = float(os.getenv("IVAS_NUMBERS_TTL", "180"))   # detik antar penyegaran daftar nomor
IVAS_POLL_MIN = float(os.getenv("IVAS_POLL_MIN", "7"))           # detik antar pengecekan /messages
# Setelah sesi selesai, nomor "didinginkan" sekian detik sebelum boleh dipakai orang lain (SMS telat)
IVAS_REUSE_COOLDOWN = float(os.getenv("IVAS_REUSE_COOLDOWN", "900"))

NUMBERS_PER_REQUEST = max(1, min(int(os.getenv("NUMBERS_PER_REQUEST", "5")), 30))  # nomor per Get Number (maks 30)
COUNTRY_COLUMNS = max(1, min(int(os.getenv("COUNTRY_COLUMNS", "2")), 3))   # kolom tombol negara (2 = kiri-kanan seperti PBD; 1 = satu kolom)
COUNTRY_FLAGS = os.getenv("COUNTRY_FLAGS", "1") == "1"                    # bendera di depan nama negara pada tombol
COUNTRIES_SHOWN = max(1, min(int(os.getenv("COUNTRIES_SHOWN", "20")), 40))   # negara per HALAMAN (halaman berikutnya lewat tombol Prev/Next, atau Cari Negara)
SESSION_MINUTES = float(os.getenv("SESSION_MINUTES", "30"))
WORKERS = max(1, min(int(os.getenv("WORKERS", "8")), 32))            # update Telegram diproses paralel (per pengguna tetap berurutan) → bot tidak macet saat ada yang lambat
POLL_INTERVAL = float(os.getenv("POLL_INTERVAL", "5"))     # detik, cek OTP ke provider saat TIDAK ada sesi aktif
POLL_FAST = float(os.getenv("POLL_FAST", "2"))             # detik, cek OTP saat ada sesi menunggu OTP (lebih cepat = OTP lebih cepat tampil)
EDIT_INTERVAL = float(os.getenv("EDIT_INTERVAL", "60"))    # detik, refresh "Last sync" walau tak ada OTP baru

OTP_GROUP_LABEL = os.getenv("OTP_GROUP_LABEL", "Link Group")      # teks tombol link grup di sesi Get Number
# Perilaku di grup/channel (bot hanya melayani chat pribadi):
GROUP_REPLY = os.getenv("GROUP_REPLY", "0") == "1"                 # 0 = bot diam di grup (anti spam /start@bot); 1 = balas info 'chat pribadi'
GROUP_NOTICE_SECONDS = float(os.getenv("GROUP_NOTICE_SECONDS", "600"))  # jeda minimum antar info per grup bila GROUP_REPLY=1
GROUP_DELETE_COMMANDS = os.getenv("GROUP_DELETE_COMMANDS", "1") == "1"  # hapus pesan perintah spam (/start, tombol menu) di grup; butuh hak admin "Hapus pesan"
GUIDE = os.getenv("GUIDE", "1") == "1"                              # petunjuk "di mana OTP muncul" di sesi, /start, dan /bantuan
REPORT_BUTTON = os.getenv("REPORT_BUTTON", "1") == "1"            # tombol "🚫 Nomor bermasalah" di sesi Get Number
BAD_NUMBER_HOURS = float(os.getenv("BAD_NUMBER_HOURS", "48"))     # nomor yang dilaporkan tidak dipakai lagi selama N jam
OTP_GROUP_URL = os.getenv("OTP_GROUP_URL", "")             # link grup/channel OTP untuk tombol "Otp Group" di bot
# Siaran OTP ke grup: ID grup/channel (-100xxxxxxxxxx) atau @username, pisah koma. Bot harus admin di sana.
def _chat_target(x: str):
    """'-100123…' → int; '9242231970' atau '-9242231970' (10 digit tanpa awalan -100) → -1009242231970;
    '@nama' tetap string."""
    d = x.lstrip("-")
    if d.isdigit() and len(d) == 10 and not x.startswith("-100"):
        return int("-100" + d)
    return int(x) if x.lstrip("-").isdigit() else x


OTP_GROUP_IDS = [_chat_target(x) for x in
                 (v.strip() for v in os.getenv("OTP_GROUP_IDS", "").split(",")) if x]
DISCUSSION_URL = os.getenv("DISCUSSION_URL", "")           # link grup diskusi → tombol "Diskusi" di postingan
BOT_URL = os.getenv("BOT_URL", "")                         # tombol "Number"; kosong = otomatis https://t.me/<username bot>
GROUP_POST_INTERVAL = float(os.getenv("GROUP_POST_INTERVAL", "2.0"))  # detik antar posting PER grup/channel (batas Telegram ±20/menit; tiap grup dikirim bersamaan)
ALLOWED_USER_IDS = _int_list(os.getenv("ALLOWED_USER_IDS", ""))  # kosong = semua boleh
TIMEZONE = ZoneInfo(os.getenv("TIMEZONE", "Asia/Jakarta"))
DB_PATH = os.getenv("DB_PATH", "bot.db")
BUTTON_STYLE = os.getenv("BUTTON_STYLE", "1") == "1"       # tombol berwarna (Bot API 9.4+); set 0 bila bermasalah

# Hanya untuk provider mock
MOCK_OTP_DELAY = float(os.getenv("MOCK_OTP_DELAY", "20"))  # detik sebelum OTP palsu muncul

# Wajib join sebelum memakai bot. Format: id|label|url(opsional) ; dipisah titik-koma
#   FORCE_JOIN=-1009242231970|GRUP OTP|https://t.me/+abc ; -1005940010868|GRUP ATENKA
# Bot harus ADMIN di setiap grup/channel. Kosong = fitur mati.
def _force_join(raw: str) -> list[dict]:
    out = []
    for part in raw.split(";"):
        bits = [b.strip() for b in part.split("|")]
        if not bits[0]:
            continue
        out.append({
            "chat": _chat_target(bits[0]),
            "label": bits[1] if len(bits) > 1 and bits[1] else f"CHANNEL {len(out) + 1}",
            "url": bits[2] if len(bits) > 2 else "",
        })
    return out


FORCE_JOIN = _force_join(os.getenv("FORCE_JOIN", ""))

# Setujui otomatis permintaan masuk ke grup/channel FORCE_JOIN (untuk link undangan "minta persetujuan admin").
# Bot harus admin dengan izin "Undang pengguna". Default mati (0); isi 1 untuk menyalakan.
AUTO_APPROVE_JOIN = os.getenv("AUTO_APPROVE_JOIN", "0") == "1"

# Get File (paket nomor): tiap tombol paket = ambil N nomor lewat getnum berulang lalu kirim .txt.
# Setiap nomor = 1 panggilan getnum ke provider (bisa memotong saldo) → batasi!
FILE_NUMBERS_PER_FILE = int(os.getenv("FILE_NUMBERS_PER_FILE", "20"))
FILE_COOLDOWN = float(os.getenv("FILE_COOLDOWN", "60"))        # detik jeda antar permintaan file per pengguna
FILE_PACKAGES = int(os.getenv("FILE_PACKAGES", "5"))           # jumlah paket yang ditampilkan
FILE_MAX_PARALLEL = int(os.getenv("FILE_MAX_PARALLEL", "2"))   # permintaan file yang diproses bersamaan

# Layanan yang ditampilkan di Get File (kode huruf kecil, pisah koma). Kosong = semua layanan.
#   FILE_SERVICES=whatsapp          → hanya WhatsApp
#   FILE_SERVICES=whatsapp,telegram → WhatsApp dan Telegram
FILE_SERVICES = {re.sub(r"[^a-z0-9]", "", x.lower()) for x in os.getenv("FILE_SERVICES", "").split(",") if x.strip()}

# Range tambahan (manual) di luar daftar aktif Zenex. Format: layanan:range ; dipisah titik-koma/koma/spasi
#   EXTRA_RANGES=whatsapp:62812XXX;whatsapp:49151XXX;whatsapp:5917XXX
# Range harus yang dikenali Zenex (awalan nomor + XXX). Bila ditolak Zenex, pengguna melihat pesan errornya.
def _extra_ranges(raw: str) -> list[tuple[str, str]]:
    out = []
    for part in re.split(r"[;,\s]+", raw.strip()):
        if ":" not in part:
            continue
        svc, rng = part.split(":", 1)
        svc, rng = re.sub(r"[^a-z0-9]", "", svc.lower()), rng.strip().upper()
        if svc and re.fullmatch(r"\d+X*", rng):
            out.append((svc, rng))
    return out


EXTRA_RANGES = _extra_ranges(os.getenv("EXTRA_RANGES", ""))

# Sumber data Live Traffic:
#   bot     = OTP yang masuk lewat bot ini (default)
#   network = feed OTP publik seluruh jaringan Zenex (global-broadcast)
TRAFFIC_SOURCE = os.getenv("TRAFFIC_SOURCE", "bot").strip().lower()

# Posting Live Traffic otomatis ke grup OTP (OTP_GROUP_IDS) tiap jam: ringkasan jam yang baru selesai.
# Dikirim pada menit ke-TRAFFIC_POST_MINUTE; dilewati bila jam itu tidak ada OTP. Default mati.
TRAFFIC_HOURLY = os.getenv("TRAFFIC_HOURLY", "0") == "1"
TRAFFIC_POST_MINUTE = int(os.getenv("TRAFFIC_POST_MINUTE", "5"))

# Pengumuman "NEW STOCK ADD" ke grup/channel saat stok nomor bertambah (hanya provider bermodel stok: iVAS).
# Tujuan: STOCK_ANNOUNCE_IDS (grup/channel, pisah koma; bot harus admin dan boleh memposting). Kosong = grup OTP.
STOCK_ANNOUNCE = os.getenv("STOCK_ANNOUNCE", "0") == "1"
STOCK_ANNOUNCE_IDS = [_chat_target(x) for x in (v.strip() for v in os.getenv("STOCK_ANNOUNCE_IDS", "").split(",")) if x]
STOCK_ANNOUNCE_MIN = max(1, int(os.getenv("STOCK_ANNOUNCE_MIN", "10")))   # tambahan minimal (nomor) per negara agar diumumkan
STOCK_CHECK_INTERVAL = float(os.getenv("STOCK_CHECK_INTERVAL", "60"))     # detik antar pengecekan
STOCK_RATE_TEXT = os.getenv("STOCK_RATE_TEXT", "0")                      # isi "RATE PER OTP"
STOCK_ANNOUNCE_USERS = os.getenv("STOCK_ANNOUNCE_USERS", "0") == "1"      # kirim juga ke chat pribadi semua pengguna bot
BROADCAST_INTERVAL = max(0.04, float(os.getenv("BROADCAST_INTERVAL", "0.06")))  # detik antar pesan siaran (batas Telegram ±30/detik)
TRAFFIC_HOURLY_USERS = os.getenv("TRAFFIC_HOURLY_USERS", "0") == "1"      # kirim juga Live Traffic per jam ke chat pribadi pengguna bot

# Penjaga kualitas: sembunyikan sementara negara yang OTP-nya hampir tidak pernah masuk.
# Dinilai dari sesi Get Number yang sudah berakhir: sesi "berhasil" = minimal 1 nomor menerima OTP.
GUARD = os.getenv("GUARD", "0") == "1"
GUARD_MIN_SESSIONS = max(3, int(os.getenv("GUARD_MIN_SESSIONS", "8")))      # minimal sesi selesai sebelum dinilai
GUARD_MIN_RATE = float(os.getenv("GUARD_MIN_RATE", "0.10"))                 # di bawah ini (10%) → disembunyikan
GUARD_WINDOW_HOURS = float(os.getenv("GUARD_WINDOW_HOURS", "12"))           # jendela penilaian
GUARD_HIDE_MINUTES = float(os.getenv("GUARD_HIDE_MINUTES", "120"))          # lama disembunyikan, lalu dicoba lagi
ADMIN_IDS = _int_list(os.getenv("ADMIN_IDS", ""))                           # ID Telegram admin (perintah /guard + notifikasi)
OTP_NOTIFY = os.getenv("OTP_NOTIFY", "1") == "1"      # kirim pesan baru (bernotifikasi) tiap OTP masuk di sesi Get Number, termasuk kode susulan

# Cakupan Live Traffic: "hourly" = direset tiap jam (default) | "daily" = akumulasi sejak 00:00 (waktu TIMEZONE), direset tengah malam.
# Dalam mode daily, posting otomatis tiap jam berisi total hari itu sampai jam tersebut; posting pertama hari baru = rekap hari kemarin (00:00 – 24:00).
TRAFFIC_RESET = os.getenv("TRAFFIC_RESET", "hourly").strip().lower()
# Tujuan posting otomatis Live Traffic (grup/channel, pisah koma). Kosong = grup OTP (OTP_GROUP_IDS).
TRAFFIC_POST_IDS = [_chat_target(x) for x in (v.strip() for v in os.getenv("TRAFFIC_POST_IDS", "").split(",")) if x]
# Posting otomatis Live Traffic setiap berapa jam (1 = tiap jam, 2 = tiap 2 jam pada jam genap: 00.05, 02.05, 04.05, …).
TRAFFIC_EVERY_HOURS = max(1, min(int(os.getenv("TRAFFIC_EVERY_HOURS", "1")), 24))
