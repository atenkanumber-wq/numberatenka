"""Uji perintah admin /diag. Jalankan: python tests/test_diag.py"""
import os
import sys
import time
from datetime import datetime, timedelta, timezone

os.environ.update(PROVIDER="mock", DB_PATH=":memory:", POLL_INTERVAL="0.1", EDIT_INTERVAL="999", IVAS_API_KEY="k", ZENEX_API_KEY="k", OTP_NOTIFY="0")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import config  # noqa: E402
from bot import Bot  # noqa: E402
from db import DB  # noqa: E402
from ivas import IvasProvider  # noqa: E402
from providers import CompositeProvider, ProviderError, ZenexProvider  # noqa: E402

fails = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name, "" if cond else f"-> {extra}")
    if not cond:
        fails.append(name)


class StubTg:
    def __init__(self):
        self.sent = []

    def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text))
        return {"message_id": 1}

    def edit_message(self, *a, **k):
        pass

    def answer_callback(self, *a, **k):
        pass


def iso(delta):
    return (datetime.now(timezone.utc) + timedelta(seconds=delta)).isoformat(timespec="seconds")


config.ADMIN_IDS = {999}
zp, iv = ZenexProvider(), IvasProvider(autostart=False)
iv._pool = [{"digits": "62811", "iso": "ID", "country": "INDONESIA", "range": ""}]
iv._pool_at = time.time()
zrows = [{"number": "+1", "nid": "a_0", "created_at": iso(-600), "otp": "x"}]
zp._request = lambda *a, **k: {"data": {"otps": zrows}}
iv._recent_messages_orig = iv._recent_messages
msgs = [{"source": "WhatsApp", "number": "62811", "message": "code 123456", "received_at": iso(-90), "range_name": "INDONESIA 36859"}]
iv._get = lambda path, params=None: {"data": msgs}

T0 = time.time()
tg = StubTg()
bot = Bot(tg, DB(":memory:"), CompositeProvider([iv, zp]))
sid = bot.db.create_session(5, 5, "whatsapp", "ID", 30)
bot.db.add_numbers(sid, [("+62811", "iv:62811@1"), ("+62812", "iv:62812@1")])
bot.db.set_otp(bot.db.active_numbers(sid)[0]["id"], "123456", "s")

# Zenex belum dipakai: bukan "gagal"
bot0 = Bot(StubTg(), DB(":memory:"), CompositeProvider([IvasProvider(autostart=False), ZenexProvider()]))
check("provider yang belum dipakai → 'belum dipakai', bukan 'BELUM PERNAH BERHASIL'", "Zenex: belum dipakai" in "\n".join(bot0.provider.diag()), bot0.provider.diag())

# sebelum ada pengecekan
bot.on_message({"chat": {"id": 999, "type": "private"}, "from": {"id": 999}, "text": "/diag"})
t0 = tg.sent[-1][1]
check("sebelum polling: provider belum dipakai terlihat jelas", "belum dipakai" in t0 and "DIAGNOSA" in t0, t0)
check("ringkasan sesi/OTP dari DB: 1 sesi live, 1 nomor menunggu, 1 OTP 1 jam", "1 Get Number" in t0 and "menunggu OTP: 1" in t0 and "1 (1 jam)" in t0, t0)

# polling sukses
iv.poll(["iv:62811@1"]); zp.poll(["1"])
bot.on_message({"chat": {"id": 999, "type": "private"}, "from": {"id": 999}, "text": "/diag"})
t1 = tg.sent[-1][1]
check("iVAS: cek OK + SMS terbaru terisi + 1 SMS terlihat", "iVAS pesan: cek terakhir OK" in t1 and "SMS terbaru di akun: -" not in t1.split("Zenex")[0] and "(1 SMS terlihat)" in t1, t1)
check("/diag langsung menjawab walau muat awal iVAS belum pernah berhasil (tidak menunggu 15 dtk)", time.time() - T0 < 5, time.time() - T0)
check("iVAS: rincian asal SMS (layanan × jumlah • range)", "Asal SMS yang masuk" in t1, t1)
check("Zenex: cek OK + SMS terbaru 10 mnt lalu", "Zenex: cek terakhir OK" in t1 and "10 mnt lalu" in t1, t1)
check("iVAS nomor: 1 di akun, bebas dihitung", "iVAS nomor: 1 di akun" in t1, t1)

# provider error → terlihat jelas
iv._msgs_at = 0
iv._get = lambda path, params=None: (_ for _ in ()).throw(ProviderError("iVAS sedang membatasi permintaan, coba lagi sebentar."))
iv._msgs = []
try:
    iv.poll(["iv:62811@1"])
except ProviderError:
    pass
iv._blocked_until = time.time() + 30
bot.on_message({"chat": {"id": 999, "type": "private"}, "from": {"id": 999}, "text": "/diag"})
t2 = tg.sent[-1][1]
check("error iVAS tampil: beruntun 1, pesan error, status DIBATASI", "ERROR beruntun 1" in t2 and "membatasi" in t2 and "DIBATASI iVAS" in t2, t2)
zp._request = lambda *a, **k: (_ for _ in ()).throw(ProviderError("Zenex: HTTP 500"))
try:
    zp.poll(["1"])
except ProviderError:
    pass
bot.on_message({"chat": {"id": 999, "type": "private"}, "from": {"id": 999}, "text": "/diag"})
check("error Zenex tampil", "Zenex: Zenex: HTTP 500" in tg.sent[-1][1] or "HTTP 500" in tg.sent[-1][1], tg.sent[-1][1])

# akses
n = len(tg.sent)
bot.on_message({"chat": {"id": 5, "type": "private"}, "from": {"id": 5}, "text": "/diag"})
check("bukan admin → tidak ada diagnosa", not any("DIAGNOSA" in t for _c, t in tg.sent[n:]), tg.sent[n:])

# antrean grup + HTML aman
class F:
    class q:
        @staticmethod
        def qsize():
            return 7

    def push(self, *a):
        pass


bot.feed = F()
bot.on_message({"chat": {"id": 999, "type": "private"}, "from": {"id": 999}, "text": "/diag"})
check("antrean grup tampil", "Antrean grup: 7 menunggu" in tg.sent[-1][1])
check("tanpa nomor lengkap pengguna di diagnosa", "62811" not in tg.sent[-1][1].replace("iVAS nomor", ""))

print("\nTOTAL GAGAL:", len(fails), fails)
sys.exit(1 if fails else 0)
