"""Uji tombol "🚫 Nomor bermasalah" + tombol Link Group. Jalankan: python tests/test_report.py"""
import os
import sys
import time

os.environ.update(PROVIDER="mock", DB_PATH=":memory:", IVAS_API_KEY="k", ZENEX_API_KEY="k")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import config  # noqa: E402
from bot import Bot  # noqa: E402
from db import DB  # noqa: E402
from providers import MockProvider, Otp  # noqa: E402

fails = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name, "" if cond else f"-> {extra}")
    if not cond:
        fails.append(name)


class StubTg:
    def __init__(self):
        self.sent, self.edits, self.answers, self.n = [], [], [], 0

    def send_message(self, chat_id, text, **kw):
        self.n += 1
        self.sent.append((chat_id, text, kw))
        return {"message_id": self.n}

    def edit_message(self, chat_id, message_id, text, **kw):
        self.edits.append((message_id, text, kw))

    def answer_callback(self, cid, text=None, alert=False):
        self.answers.append((text, alert))


class Prov(MockProvider):
    def __init__(self):
        super().__init__()
        self.released = []

    def release(self, refs):
        self.released += list(refs)


def labels(markup):
    return [[b["text"] for b in row] for row in markup["inline_keyboard"]]


config.OTP_GROUP_URL = "https://t.me/grup"
config.REPORT_BUTTON = True
tg, prov = StubTg(), Prov()
bot = Bot(tg, DB(":memory:"), prov, None)
bot.start_session(5, 5, "whatsapp", "MA")
s = bot.db.active_session_of(5)
nums = bot.db.active_numbers(s["id"])
text, mk = bot.render_session(s)
L = labels(mk)
check("sesi punya tombol 🚫 Nomor bermasalah + Link Group", ["🚫 Nomor bermasalah"] in L and L[-1] == ["Link Group"], L)
check("Link Group = url", mk["inline_keyboard"][-1][0]["url"] == "https://t.me/grup")


def tap(data, user=5, chat=5, mid=1):
    bot.on_callback({"id": "cb", "from": {"id": user}, "data": data, "message": {"chat": {"id": chat, "type": "private"}, "message_id": mid}})


# bukan pemilik sesi → ditolak
tg.answers.clear()
tap(f"bn:{s['id']}", user=99)
check("bukan pemilik sesi → ditolak, tidak ada laporan", tg.answers and tg.answers[-1][1] is True and bot.db.bad_count(0) == 0, tg.answers)

# satu nomor sudah dapat OTP → tidak ikut dilaporkan
bot.db.set_otp(nums[0]["id"], "123456", "sig")
old_numbers = [n["number"] for n in nums]
tap(f"bn:{s['id']}")
check("4 nomor tanpa OTP dilaporkan, yang sudah dapat OTP tidak", bot.db.bad_count(0) == 4, bot.db.bad_count(0))
bad = bot.db.busy_numbers(0)
digits = lambda n: "".join(c for c in n if c.isdigit())
check("nomor bermasalah masuk daftar hindari, nomor ber-OTP tidak", all(digits(n["number"]) in bad for n in nums[1:]) and bot.db.conn.execute("SELECT 1 FROM bad_numbers WHERE digits=?", (digits(nums[0]["number"]),)).fetchone() is None, bad)
new_s = bot.db.active_session_of(5)
check("sesi diganti nomor baru (sesi lama ditutup)", new_s and new_s["id"] != s["id"] and bot.db.get_session(s["id"])["status"] == "closed")
check("nomor di-release ke provider (hanya yang tanpa OTP)", set(prov.released) >= {n["ref"] for n in nums[1:]} and nums[0]["ref"] not in prov.released, prov.released)

# semua sudah dapat OTP → toast, tombol disembunyikan
for n in bot.db.active_numbers(new_s["id"]):
    bot.db.set_otp(n["id"], "111111", "x")
_t, mk2 = bot.render_session(bot.db.get_session(new_s["id"]))
check("semua nomor ber-OTP → tombol laporan hilang", ["🚫 Nomor bermasalah"] not in labels(mk2), labels(mk2))
tg.answers.clear()
before = bot.db.bad_count(0)
tap(f"bn:{new_s['id']}")
check("tekan saat semua ber-OTP → toast, tidak melapor", bot.db.bad_count(0) == before and tg.answers and "sudah menerima OTP" in tg.answers[-1][0], tg.answers)

# sesi sudah berakhir
bot.end_session(bot.db.get_session(new_s["id"]), "closed", "selesai")
tg.answers.clear()
tap(f"bn:{new_s['id']}")
check("sesi berakhir → ditolak", tg.answers and "berakhir" in tg.answers[-1][0], tg.answers)

# masa hindari habis → nomor boleh dipakai lagi
bot.db.bad_ttl = 0.0
time.sleep(0.01)
check("setelah BAD_NUMBER_HOURS lewat, nomor tidak lagi dihindari", all(digits(n["number"]) not in bot.db.busy_numbers(0) for n in nums[1:]))
bot.db.bad_ttl = 48 * 3600

# lapor ulang nomor yang sama → hitungan naik, bukan baris baru
bot.db.report_bad([nums[1]["number"]], 5, "whatsapp", "MA")
row = bot.db.conn.execute("SELECT reports FROM bad_numbers WHERE digits=?", (digits(nums[1]["number"]),)).fetchone()
check("lapor ulang → reports=2", row["reports"] == 2, dict(row))

# REPORT_BUTTON=0 → tombol tidak muncul
config.REPORT_BUTTON = False
s3 = bot.db.get_session(new_s["id"])
bot.start_session(6, 6, "whatsapp", "MA")
_t, mk3 = bot.render_session(bot.db.active_session_of(6))
check("REPORT_BUTTON=0 → tidak ada tombol laporan", ["🚫 Nomor bermasalah"] not in labels(mk3), labels(mk3))

# /diag menampilkan jumlah laporan
config.ADMIN_IDS = [5]
tg.sent.clear()
bot.cmd_diag(5)
check("/diag menampilkan nomor dilaporkan", "Nomor dilaporkan bermasalah" in tg.sent[-1][1], tg.sent[-1][1])

sys.exit(1 if fails else 0)
