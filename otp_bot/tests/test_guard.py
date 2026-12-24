"""Uji penjaga kualitas negara. Jalankan: python tests/test_guard.py"""
import os
import sys
import time

os.environ.update(PROVIDER="mock", DB_PATH=":memory:", POLL_INTERVAL="0.1", EDIT_INTERVAL="999", MOCK_OTP_DELAY="9999")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import config  # noqa: E402
from bot import Bot  # noqa: E402
from db import DB  # noqa: E402
from providers import MockProvider  # noqa: E402

fails = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name, "" if cond else f"-> {extra}")
    if not cond:
        fails.append(name)


class StubTg:
    def __init__(self):
        self.sent, self.edits, self.n = [], [], 0

    def send_message(self, chat_id, text, **kw):
        self.n += 1
        self.sent.append((chat_id, text, kw))
        return {"message_id": self.n}

    def edit_message(self, chat_id, message_id, text, **kw):
        self.edits.append((message_id, text, kw))

    def answer_callback(self, *a, **k):
        pass

    def send_document(self, *a, **k):
        self.sent.append(("doc", a, k))


config.GUARD, config.GUARD_MIN_SESSIONS, config.GUARD_MIN_RATE = True, 8, 0.10
config.GUARD_WINDOW_HOURS, config.GUARD_HIDE_MINUTES, config.ADMIN_IDS = 12, 120, {999}
config.FILE_SERVICES = set()


def new():
    tg = StubTg()
    return Bot(tg, DB(":memory:"), MockProvider()), tg


def sessions(bot, service, country, n, with_otp=0, kind="live", status="expired", start_id=1000):
    for i in range(n):
        sid = bot.db.create_session(start_id + i, start_id + i, service, country, 30, kind=kind)
        bot.db.add_numbers(sid, [(f"+{country}{sid}0", f"r{sid}0"), (f"+{country}{sid}1", f"r{sid}1")])
        if i < with_otp:
            bot.db.set_otp(bot.db.active_numbers(sid)[0]["id"], "123456")
        if status != "active":
            bot.db.close_session(sid, status)


def ids(bot, service="whatsapp"):
    return {c.code for c in bot.visible_countries(service)}


# 1) cukup sesi + hampir tak ada OTP → disembunyikan; admin diberi tahu
bot, tg = new()
sessions(bot, "whatsapp", "ID", 8, with_otp=0)
bot.guard_eval()
check("8 sesi selesai, 0 OTP → ID disembunyikan", "ID" not in ids(bot) and "MA" in ids(bot), ids(bot))
check("admin diberi tahu (0 dari 8 sesi)", any(c == 999 and "INDONESIA" in t and "0 dari 8" in t for c, t, _k in tg.sent), tg.sent)
check("layanan lain untuk negara sama tidak ikut disembunyikan", "ID" in ids(bot, "telegram"), ids(bot, "telegram"))
text, markup = bot.countries_view("whatsapp")
check("daftar negara di bot tidak menampilkan ID", not any("INDONESIA" in b["text"] for row in markup["inline_keyboard"] for b in row), text)
text, markup = bot.search_view("whatsapp", "indonesia")
check("hasil Cari Negara tidak menampilkan ID", not any("INDONESIA" in b["text"] for row in markup["inline_keyboard"] for b in row), markup)
check("Get File tidak menawarkan paket WhatsApp-ID", all(not (sv.code == "whatsapp" and c.code == "ID") for _st, sv, c in bot.top_packages(50)) and any(sv.code == "whatsapp" for _st, sv, c in bot.top_packages(50)))
n0 = len(tg.sent)
bot.start_session(5, 5, "whatsapp", "ID")
check("tombol lama ID → ditolak dengan pesan, tidak ada sesi", bot.db.active_session_of(5) is None and "dinonaktifkan sementara" in tg.sent[-1][1], tg.sent[-1])
msgs_before = len(tg.sent)
bot.guard_eval()
check("evaluasi ulang tidak memberi notifikasi ganda", len(tg.sent) == msgs_before)

# 2) di bawah minimal, atau tingkat sukses cukup → tidak disembunyikan
b2, _ = new()
sessions(b2, "whatsapp", "ID", 7, 0)
b2.guard_eval()
check("hanya 7 sesi (< minimal 8) → tidak dinilai", "ID" in ids(b2))
b3, _ = new()
sessions(b3, "whatsapp", "ID", 8, with_otp=3)
b3.guard_eval()
check("8 sesi, 3 dapat OTP (37%) → tetap tampil", "ID" in ids(b3))
b3x, _ = new()
sessions(b3x, "whatsapp", "ID", 20, with_otp=2)
b3x.guard_eval()
check("20 sesi, 2 OTP (10%) tepat di batas → tetap tampil", "ID" in ids(b3x))

# 3) yang tidak dihitung: sesi aktif, sesi file; layanan terpisah
b4, _ = new()
sessions(b4, "whatsapp", "ID", 10, 0, status="active")
sessions(b4, "whatsapp", "ID", 10, 0, kind="file", start_id=2000)
b4.guard_eval()
check("sesi aktif dan sesi file tidak dihitung", "ID" in ids(b4))
b5, _ = new()
sessions(b5, "whatsapp", "ID", 8, 0)
sessions(b5, "telegram", "ID", 8, 6, start_id=3000)
b5.guard_eval()
check("per layanan: whatsapp-ID disembunyikan, telegram-ID tidak", b5.is_hidden("whatsapp", "ID") and not b5.is_hidden("telegram", "ID"))

# 4) masa sembunyi habis → tampil lagi; sesi lama tidak langsung menyembunyikan ulang; sesi buruk baru → sembunyi lagi
with bot.db.lock, bot.db.conn:   # sesi buruk tadi terjadi sebelum masa sembunyi (2 jam lalu)
    bot.db.conn.execute("UPDATE sessions SET created_at=created_at-7200")
st = bot._guard_state()
st["whatsapp|ID"]["until"] = time.time() - 1
bot.db.set_meta("guard_state", __import__("json").dumps(st))
check("masa sembunyi habis → ID tampil lagi (uji coba ulang)", "ID" in ids(bot))
bot.guard_eval()
check("sesi lama tidak dihitung lagi → belum disembunyikan ulang", "ID" in ids(bot))
time.sleep(0.05)
sessions(bot, "whatsapp", "ID", 8, 0, start_id=4000)
bot.guard_eval()
check("8 sesi baru juga gagal → disembunyikan lagi", "ID" not in ids(bot))

# 5) perintah /guard: hanya admin; status dan buka manual
tg.sent.clear()
bot.on_message({"chat": {"id": 999, "type": "private"}, "from": {"id": 999}, "text": "/guard"})
check("/guard admin: menampilkan daftar tersembunyi", tg.sent and "INDONESIA" in tg.sent[-1][1] and "Penjaga negara" in tg.sent[-1][1], tg.sent)
tg.sent.clear()
bot.on_message({"chat": {"id": 5, "type": "private"}, "from": {"id": 5}, "text": "/guard"})
check("/guard bukan admin: tidak ada info penjaga", not any("Penjaga negara" in str(x) for x in tg.sent), tg.sent)
bot.on_message({"chat": {"id": 999, "type": "private"}, "from": {"id": 999}, "text": "/guard buka id"})
check("/guard buka ID → negara tampil lagi", "ID" in ids(bot), ids(bot))

# 6) restart: status tersimpan di DB
b6, _ = new()
sessions(b6, "whatsapp", "DE", 9, 0)
b6.guard_eval()
b6b = Bot(StubTg(), b6.db, MockProvider())
check("setelah restart status tetap (DE masih disembunyikan)", b6b.is_hidden("whatsapp", "DE"))
check("status tersimpan di DB meta", "whatsapp|DE" in b6b._guard_state())

# 7) GUARD=0: tidak ada efek
config.GUARD = False
b7, _ = new()
sessions(b7, "whatsapp", "ID", 12, 0)
b7.guard_eval()
check("GUARD=0 → tidak menyembunyikan apa pun", "ID" in ids(b7) and not b7.is_hidden("whatsapp", "ID"))

print("\nTOTAL GAGAL:", len(fails), fails)
sys.exit(1 if fails else 0)
