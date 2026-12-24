"""Uji OTP susulan / kirim ulang (kode sama maupun baru). Jalankan: python tests/test_resend.py"""
import os
import sqlite3
import sys
import tempfile

os.environ.update(PROVIDER="mock", DB_PATH=":memory:", POLL_INTERVAL="0.1", EDIT_INTERVAL="999", IVAS_API_KEY="k", ZENEX_API_KEY="k")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import config  # noqa: E402
from bot import Bot  # noqa: E402
from db import DB  # noqa: E402
from ivas import IvasProvider  # noqa: E402
from providers import MockProvider, Otp, ZenexProvider  # noqa: E402

fails = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name, "" if cond else f"-> {extra}")
    if not cond:
        fails.append(name)


# 1) Zenex: SMS baru ber-kode sama punya tanda berbeda; data yang sama dibaca ulang → tanda sama
zp = ZenexProvider()
rows = [{"number": "+212600000001", "nid": "n1_0", "created_at": "2026-12-06T01:00:00Z", "otp": "WhatsApp code 111-222"}]
zp._request = lambda *a, **k: {"data": {"otps": rows}}
a = zp.poll(["212600000001"])["212600000001"]
b = zp.poll(["212600000001"])["212600000001"]
rows.append({"number": "+212600000001", "nid": "n1_1", "created_at": "2026-12-06T01:02:00Z", "otp": "WhatsApp code 111-222"})
c = zp.poll(["212600000001"])["212600000001"]
rows.append({"number": "+212600000001", "nid": "n1_2", "created_at": "2026-12-06T01:04:00Z", "otp": "WhatsApp code 333-444"})
d = zp.poll(["212600000001"])["212600000001"]
check("Zenex: kode 111222, dibaca dua kali → tanda sama (bukan OTP baru)", str(a) == "111222" and a.sig == b.sig and a.sig, (a, a.sig, b.sig))
check("Zenex: SMS kedua kode SAMA → tanda berbeda (OTP baru)", str(c) == "111222" and c.sig != a.sig, (c.sig, a.sig))
check("Zenex: SMS ketiga kode baru → 333444", str(d) == "333444" and d.sig != c.sig)

# 2) iVAS: sama
iv = IvasProvider(autostart=False)
ref = "iv:62883000001@1000"
msgs = [{"number": "62883000001", "message": "Your code: 654321", "received_at": "2026-12-06T01:00:00+00:00"}]
iv._recent_messages = lambda: msgs
x = iv.poll([ref])[ref]
y = iv.poll([ref])[ref]
msgs.insert(0, {"number": "62883000001", "message": "Your code: 654321", "received_at": "2026-12-06T01:03:00+00:00"})
z = iv.poll([ref])[ref]
msgs.insert(0, {"number": "62883000001", "message": "Your code: 987654", "received_at": "2026-12-06T01:05:00+00:00"})
w = iv.poll([ref])[ref]
check("iVAS: dibaca dua kali → tanda sama", str(x) == "654321" and x.sig == y.sig, (x.sig, y.sig))
check("iVAS: SMS baru dengan kode sama → tanda berbeda", str(z) == "654321" and z.sig != x.sig)
check("iVAS: kode baru → 987654", str(w) == "987654" and w.sig != z.sig)


# 3) Bot: notifikasi + siaran grup tiap OTP baru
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


class Feed:
    bot_url = ""

    def __init__(self):
        self.events = []

    def push(self, ev):
        self.events.append(ev)

    def post_text(self, *a, **k):
        pass


class Prov(MockProvider):
    out = {}

    def poll(self, refs):
        return {r: v for r, v in self.out.items() if r in refs}


tg, feed, prov = StubTg(), Feed(), Prov()
bot = Bot(tg, DB(":memory:"), prov, feed)
config.OTP_NOTIFY = True
bot.start_session(5, 5, "whatsapp", "MA")
s = bot.db.active_session_of(5)
num = bot.db.active_numbers(s["id"])[0]
tg.sent.clear()

prov.out = {num["ref"]: Otp("111222", "sigA")}
bot.watch_once()
notes = [t for _c, t, _k in tg.sent if "OTP baru" in t]
check("OTP pertama → 1 notifikasi tanpa 'kode ke-'", len(notes) == 1 and "kode ke-" not in notes[0] and num["number"] in notes[0], tg.sent)
btn_txt = [k["reply_markup"]["inline_keyboard"][0][0] for _c, t, k in tg.sent if "OTP baru" in t][0]
check("notifikasi punya tombol salin kode", btn_txt.get("copy_text", {}).get("text") == "111222", btn_txt)
bot.watch_once(); bot.watch_once()
check("poll ulang (tanda sama) → tidak ada notifikasi/siaran ganda", len([t for _c, t, _k in tg.sent if "OTP baru" in t]) == 1 and len(feed.events) == 1)

prov.out = {num["ref"]: Otp("111222", "sigB")}      # SMS baru, KODE SAMA
bot.watch_once()
n2 = bot.db.active_numbers(s["id"])[0]
notes = [t for _c, t, _k in tg.sent if "OTP baru" in t]
check("kode sama dikirim ulang → tampil lagi: notifikasi 'kode ke-2' + siaran grup lagi", len(notes) == 2 and "kode ke-2" in notes[1] and len(feed.events) == 2 and n2["otp_count"] == 2, (notes, n2["otp_count"]))

prov.out = {num["ref"]: Otp("333444", "sigC")}      # kode baru
bot.watch_once()
n3 = bot.db.active_numbers(s["id"])[0]
check("kode baru → menimpa, 'kode ke-3', tombol di pesan sesi menampilkan kode terbaru", n3["otp"] == "333444" and n3["otp_count"] == 3 and "kode ke-3" in [t for _c, t, _k in tg.sent if "OTP baru" in t][-1], dict(n3))
last_edit_markup = bot.tg.edits[-1][2]["reply_markup"]["inline_keyboard"][0]
check("pesan sesi diperbarui dengan kode terbaru", any("333444" in b["text"] for b in last_edit_markup), last_edit_markup)
check("nomor tetap aktif menerima SMS berikutnya (sesi belum ditutup)", bot.db.active_session_of(5) is not None and len(bot.db.active_numbers(s["id"])) == config.NUMBERS_PER_REQUEST)

# 4) tanpa tanda (provider lama): bandingkan kode
prov.out = {num["ref"]: "333444"}
cnt = len(tg.sent)
bot.watch_once()
check("tanpa tanda: kode sama → bukan OTP baru", len([t for _c, t, _k in tg.sent[cnt:] if "OTP baru" in t]) == 0)
prov.out = {num["ref"]: "555666"}
bot.watch_once()
check("tanpa tanda: kode beda → OTP baru", bot.db.active_numbers(s["id"])[0]["otp"] == "555666")

# 5) tombol Cek OTP tidak menambah notifikasi; sesi file tanpa notifikasi; OTP_NOTIFY=0 mematikan
prov.out = {num["ref"]: Otp("777888", "sigD")}
cnt = len(tg.sent)
bot._sync_session(bot.db.get_session(s["id"]))
check("sinkron manual (Cek OTP) tidak mengirim notifikasi dobel", not [t for _c, t, _k in tg.sent[cnt:] if "OTP baru" in t])
fsid = bot.db.create_session(6, 6, "whatsapp", "MA", 30, kind="file")
bot.db.add_numbers(fsid, [("+2126111", "fref1")])
prov.out = {"fref1": Otp("999000", "sigF")}
cnt = len(tg.sent)
bot.watch_once()
check("sesi Get File: OTP tersimpan tanpa notifikasi per nomor", bot.db.active_numbers(fsid)[0]["otp"] == "999000" and not [t for _c, t, _k in tg.sent[cnt:] if "OTP baru" in t])
config.OTP_NOTIFY = False
prov.out = {num["ref"]: Otp("121212", "sigE")}
cnt = len(tg.sent)
bot.watch_once()
check("OTP_NOTIFY=0 → tidak ada notifikasi, OTP tetap tersimpan", not [t for _c, t, _k in tg.sent[cnt:] if "OTP baru" in t] and bot.db.active_numbers(s["id"])[0]["otp"] == "121212")

# 6) migrasi bot.db lama tanpa kolom otp_sig/otp_count
tmp = os.path.join(tempfile.mkdtemp(), "old.db")
c = sqlite3.connect(tmp)
c.executescript("""CREATE TABLE sessions(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,chat_id INTEGER NOT NULL,message_id INTEGER,
service TEXT NOT NULL,country TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'active',created_at REAL NOT NULL,expires_at REAL NOT NULL);
CREATE TABLE numbers(id INTEGER PRIMARY KEY AUTOINCREMENT,session_id INTEGER NOT NULL,number TEXT NOT NULL,ref TEXT NOT NULL,active INTEGER NOT NULL DEFAULT 1,otp TEXT,otp_at REAL);
INSERT INTO sessions(user_id,chat_id,service,country,created_at,expires_at) VALUES(1,1,'whatsapp','ID',1,2);
INSERT INTO numbers(session_id,number,ref,otp) VALUES(1,'+62811','r1','123456');""")
c.commit(); c.close()
dbo = DB(tmp)
row = dbo.active_numbers(1)[0]
dbo.set_otp(row["id"], "654321", "s1")
row = dbo.active_numbers(1)[0]
check("bot.db lama: kolom otp_sig & otp_count ditambah otomatis, data lama utuh", row["otp"] == "654321" and row["otp_sig"] == "s1" and row["otp_count"] == 1, dict(row))

print("\nTOTAL GAGAL:", len(fails), fails)
sys.exit(1 if fails else 0)
