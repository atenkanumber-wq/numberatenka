"""Uji Get File berbentuk paket. Jalankan: python tests/test_getfile.py"""
import os
import sqlite3
import sys
import tempfile
import threading
import time

os.environ.update(PROVIDER="mock", DB_PATH=":memory:", FILE_NUMBERS_PER_FILE="8", FILE_COOLDOWN="60",
                  FILE_PACKAGES="5", MOCK_OTP_DELAY="0")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import config  # noqa: E402
from bot import Bot  # noqa: E402
from db import DB  # noqa: E402
from providers import MockProvider, ProviderError  # noqa: E402

fails = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name, "" if cond else f"-> {extra}")
    if not cond:
        fails.append(name)


class StubTg:
    deleted, del_fail = None, False

    def call(self, method, **kw):
        if method == "deleteMessage":
            if self.del_fail:
                raise RuntimeError("not enough rights")
            self.deleted = (self.deleted or []) + [(kw["chat_id"], kw["message_id"])]
        return True

    def __init__(self):
        self.sent, self.edits, self.docs, self.answers, self.n = [], [], [], [], 0
        self.lock = threading.Lock()

    def send_message(self, chat_id, text, **kw):
        with self.lock:
            self.n += 1
            self.sent.append((chat_id, text, kw))
            return {"message_id": self.n}

    def edit_message(self, chat_id, message_id, text, **kw):
        self.edits.append((message_id, text, kw))

    def send_document(self, chat_id, filename, content, caption=""):
        self.docs.append((chat_id, filename, content.decode(), caption))

    def answer_callback(self, cid, text="", alert=False):
        self.answers.append((text, alert))


class Prov(MockProvider):
    delay, fail, otps = 0.0, False, {}

    def acquire(self, service, country, count):
        time.sleep(self.delay)
        if self.fail:
            raise ProviderError("Zenex: saldo tidak cukup")
        return super().acquire(service, country, count)

    def poll(self, refs):
        return {r: c for r, c in self.otps.items() if r in refs}


class Feed:
    def __init__(self):
        self.events = []

    def push(self, ev):
        self.events.append(ev)


def wait_idle(bot, timeout=5):
    t0 = time.time()
    while bot.file_busy and time.time() - t0 < timeout:
        time.sleep(0.02)
    time.sleep(0.05)


def btns(kw):
    return [b for row in kw["reply_markup"]["inline_keyboard"] for b in row]


tg, prov, feed = StubTg(), Prov(), Feed()
bot = Bot(tg, DB(":memory:"), prov, feed)
U1, U2 = {"id": 1, "first_name": "A"}, {"id": 2, "first_name": "B"}


def say(text, user=U1):
    bot.handle({"update_id": 1, "message": {"from": user, "chat": {"id": user["id"]}, "text": text}})


def tap(data, user=U1, mid=10):
    bot.handle({"update_id": 1, "callback_query": {"id": "cb", "from": user, "data": data,
                                                    "message": {"message_id": mid, "chat": {"id": user["id"]}}}})


# 1) daftar paket
say("📁 Get File")
_, text, kw = tg.sent[-1]
bl = btns(kw)
pk = [b for b in bl if b.get("callback_data", "").startswith("fp:")]
check("tabel LAYANAN/NEGARA/KODE dalam <pre>", "DOWNLOAD FILE NOMOR" in text and "<pre>" in text
      and "LAYANAN" in text and "NEGARA" in text and "KODE" in text, text)
check("5 paket (stok terbesar dulu: MAROKO 01 WHATSAPP)", len(pk) == 5 and "MAROKO 01 [WHATSAPP]" in pk[0]["text"] and "MA-01" in text, [b["text"] for b in pk])
check("ada tombol Riwayat & Back Menu", [b["text"] for b in bl[-2:]] == ["📜 Riwayat 24 jam", "Back Menu"], bl[-2:])
check("callback_data ≤ 64 byte", all(len(b["callback_data"].encode()) <= 64 for b in bl))

# 2) ambil paket → file .txt (thread)
tap(pk[0]["callback_data"])
wait_idle(bot)
check("file dikirim dengan 8 nomor +212 unik", len(tg.docs) == 1 and len(tg.docs[0][2].split()) == 8
      and len(set(tg.docs[0][2].split())) == 8 and all(x.startswith("+212") for x in tg.docs[0][2].split()), tg.docs)
fname = tg.docs[0][1]
check("nama file aman (huruf/angka/_-.)", fname.endswith(".txt") and all(c.isalnum() or c in "._-" for c in fname), fname)
check("caption informatif", "MAROKO 01 [WHATSAPP]" in tg.docs[0][3] and "8 nomor" in tg.docs[0][3], tg.docs[0][3])
check("pesan '⏳ Menyiapkan' diubah jadi '✅ siap'", any("✅" in e[1] and "siap" in e[1] for e in tg.edits), tg.edits)
sess = bot.db.active_sessions_of(1)
check("sesi 'file' tercatat dengan 8 nomor", len(sess) == 1 and sess[0]["kind"] == "file" and len(bot.db.active_numbers(sess[0]["id"])) == 8)

# 3) cooldown
tap(pk[0]["callback_data"])
check("cooldown: permintaan kedua ditolak", tg.answers[-1][1] is True and "Tunggu" in tg.answers[-1][0], tg.answers[-1])
check("tidak ada file kedua", len(tg.docs) == 1)

# 4) kode paket naik menjadi 02
say("📁 Get File")
check("kode paket berikutnya MAROKO 02 / MA-02", "MAROKO 02" in tg.sent[-1][1] and "MA-02" in tg.sent[-1][1], tg.sent[-1][1])

# 5) sesi file tidak mengganggu sesi live & sebaliknya
tap("c:whatsapp:ID")
live = bot.db.active_session_of(1)
check("sesi live terpisah dari sesi file", live is not None and live["kind"] == "live"
      and len(bot.db.active_sessions_of(1)) == 2)
check("sesi file tetap aktif setelah Get Number", any(s["kind"] == "file" and s["status"] == "active" for s in bot.db.active_sessions_of(1)))

# 6) OTP untuk nomor di file → ke grup OTP + Cek OTP
fnum = bot.db.active_numbers(sess[0]["id"])[0]
prov.otps = {fnum["ref"]: "654321"}
bot.watch_once()
check("OTP nomor file diposting ke grup OTP", any(e["code"] == "654321" and e["number"] == fnum["number"] for e in feed.events), feed.events)
say("🔍 Cek OTP")
check("Cek OTP menampilkan OTP nomor dari file", "654321" in tg.sent[-1][1] and fnum["number"] in tg.sent[-1][1], tg.sent[-1][1])

# 7) pengguna lain tidak terblokir saat file dibuat (thread)
prov.delay = 1.0
bot.file_last.clear()
tap(pk[1]["callback_data"], user=U2)
t0 = time.time()
say("/start", user=U1)
check("pengguna lain dilayani cepat saat file diproses", time.time() - t0 < 0.5 and "Halo" in tg.sent[-1][1], time.time() - t0)
tap(pk[1]["callback_data"], user=U2)
check("permintaan ganda saat masih diproses ditolak", "masih diproses" in tg.answers[-1][0], tg.answers[-1])
wait_idle(bot, 6)
check("file pengguna ke-2 selesai", len(tg.docs) == 2 and tg.docs[1][0] == 2, [d[:2] for d in tg.docs])
prov.delay = 0

# 8) provider error → pesan ramah + cooldown tidak terpakai
prov.fail = True
bot.file_last.clear()
before = len(tg.docs)
tap(pk[2]["callback_data"], user=U1)
wait_idle(bot)
check("error provider → ⚠️ ke pengguna, tanpa file", len(tg.docs) == before and any("saldo tidak cukup" in e[1] for e in tg.edits), tg.edits[-1:])
prov.fail = False
tap(pk[2]["callback_data"], user=U1)
wait_idle(bot)
check("cooldown tidak terhitung untuk permintaan gagal", len(tg.docs) == before + 1, len(tg.docs))

# 9) Riwayat & Back Menu
tap("fh")
check("Riwayat 24 jam tetap tersedia", tg.docs[-1][1].startswith("riwayat_") and "654321" in tg.docs[-1][2], tg.docs[-1][1])
tap("bm", mid=33)
check("Back Menu", tg.edits[-1][0] == 33 and "menu utama" in tg.edits[-1][1], tg.edits[-1])

# 10) migrasi bot.db lama (tanpa kolom kind)
path = os.path.join(tempfile.mkdtemp(), "old.db")
c = sqlite3.connect(path)
c.executescript("""CREATE TABLE sessions(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,chat_id INTEGER NOT NULL,
message_id INTEGER,service TEXT NOT NULL,country TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'active',created_at REAL NOT NULL,expires_at REAL NOT NULL);
CREATE TABLE numbers(id INTEGER PRIMARY KEY AUTOINCREMENT,session_id INTEGER NOT NULL,number TEXT NOT NULL,ref TEXT NOT NULL,active INTEGER NOT NULL DEFAULT 1,otp TEXT,otp_at REAL);
INSERT INTO sessions(user_id,chat_id,service,country,created_at,expires_at) VALUES(5,5,'whatsapp','MA',1,9999999999);""")
c.commit(); c.close()
d = DB(path)
check("migrasi DB lama: sesi lama jadi 'live'", d.active_session_of(5)["kind"] == "live")
d2 = DB(path)  # jalankan lagi: idempoten
check("migrasi idempoten (buka dua kali)", d2.active_session_of(5) is not None)

# 11) FILE_SERVICES: hanya layanan tertentu
config.FILE_SERVICES = {"whatsapp"}
say("📁 Get File")
pk2 = [b for b in btns(tg.sent[-1][2]) if b.get("callback_data", "").startswith("fp:")]
check("FILE_SERVICES=whatsapp → semua paket WhatsApp", pk2 and all(b["callback_data"].startswith("fp:whatsapp:") for b in pk2)
      and all("[WHATSAPP]" in b["text"] for b in pk2), [b["text"] for b in pk2])
config.FILE_SERVICES = {"telegram", "facebook"}
say("📁 Get File")
pk3 = [b for b in btns(tg.sent[-1][2]) if b.get("callback_data", "").startswith("fp:")]
check("beberapa layanan: WhatsApp tidak muncul", pk3 and not any("WHATSAPP" in b["text"] for b in pk3), [b["text"] for b in pk3])
config.FILE_SERVICES = set()

# 12) kode telepon baru dikenali
from countries import lookup_dial  # noqa: E402
check("kode telepon: 261→MG, 291→ER, 245→GW, 226→BF, 228→TG",
      [lookup_dial(x)[0] for x in ("261331234", "291712345", "245955123", "226701234", "228901234")] == ["MG", "ER", "GW", "BF", "TG"])

# 13) banyak negara & banyak nomor
from bot import copy_all  # noqa: E402
config.COUNTRIES_SHOWN = 3
_t, mk = bot.countries_view("whatsapp")
check("COUNTRIES_SHOWN=3 → 2 baris (2 kolom: 2+1) + nav + Cari + Kembali", [len(r) for r in mk["inline_keyboard"]] == [2, 1, 2, 1, 1], [len(r) for r in mk["inline_keyboard"]])
check("halaman 1: 1/3 + Next (tanpa Prev)", [b["text"] for b in mk["inline_keyboard"][2]] == ["1/3", "Next ▶️"], mk["inline_keyboard"][2])
_t, mk2 = bot.countries_view("whatsapp", 1)
check("halaman tengah: Prev, 2/3, Next", [b["text"] for b in mk2["inline_keyboard"][-3]] == ["◀️ Prev", "2/3", "Next ▶️"], mk2["inline_keyboard"][-3])
_t, mk3 = bot.countries_view("whatsapp", 99)
check("halaman terakhir: Prev + 3/3 (tanpa Next), halaman di luar batas dirapikan", [b["text"] for b in mk3["inline_keyboard"][-3]] == ["◀️ Prev", "3/3"], mk3["inline_keyboard"][-3])
check("tombol negara ada bendera + callback c:", all(b["callback_data"].startswith("c:") and b["text"][0] != " " and len(b["text"]) > 4 for r in mk["inline_keyboard"][:2] for b in r))
config.COUNTRY_COLUMNS = 1
_t, mk1 = bot.countries_view("whatsapp")
check("COUNTRY_COLUMNS=1 → kembali satu kolom", [len(r) for r in mk1["inline_keyboard"][:3]] == [1, 1, 1], mk1["inline_keyboard"][:3])
config.COUNTRY_COLUMNS = 2
config.COUNTRIES_SHOWN = 20
_t, mk = bot.countries_view("whatsapp")
check("COUNTRIES_SHOWN=20 → semua 8 negara mock tampil dalam 4 baris 2 kolom, tanpa nav", len(mk["inline_keyboard"]) == 4 + 2 and all(len(r) == 2 for r in mk["inline_keyboard"][:4]), [len(r) for r in mk["inline_keyboard"]])
nums30 = [f"+62812{i:07d}" for i in range(30)]
ca = copy_all(nums30)
check("SALIN ALL: ≤ 256 karakter & hanya nomor utuh", len(ca) <= 256 and all(len(x) == 13 for x in ca.split("\n")) and 15 <= len(ca.split("\n")) < 30, (len(ca), len(ca.split("\n"))))
check("SALIN ALL: sedikit nomor → semua ikut", copy_all(nums30[:5]) == "\n".join(nums30[:5]))
config.NUMBERS_PER_REQUEST = 30
tg2 = StubTg(); b2 = Bot(tg2, DB(":memory:"), Prov())
b2.start_session(9, 9, "whatsapp", "MA")
kb = tg2.sent[-1][2]["reply_markup"]["inline_keyboard"]
check("30 nomor dalam satu sesi: tombol < 100 dan copy-all valid",
      sum(len(r) for r in kb) < 100 and all(len(b["copy_text"]["text"]) <= 256 for r in kb for b in r if "copy_text" in b), sum(len(r) for r in kb))
config.NUMBERS_PER_REQUEST = 5

# 14) bot hanya melayani chat pribadi (grup diskusi tidak boleh mengeluarkan nomor)
tg3 = StubTg(); b3 = Bot(tg3, DB(":memory:"), Prov())
G = {"id": -1005940010868, "type": "supergroup"}
def gsay(text, user=None):
    b3.handle({"update_id": 1, "message": {"from": user or {"id": 77, "first_name": "G"}, "chat": G, "text": text}})
gsay("halo semuanya")
check("obrolan biasa di grup diabaikan", not tg3.sent)
gsay("/start@NUMBERATENKA27bot"); gsay("/start@NUMBERATENKA27bot"); gsay("📱 Get Number")
check("default: bot DIAM di grup (anti spam /start@bot), tidak ada sesi", not tg3.sent and not b3.db.active_sessions(), tg3.sent)
config.GROUP_REPLY = True
gsay("📱 Get Number")
check("Get Number di grup: tidak ada nomor, hanya info + hapus keyboard",
      len(tg3.sent) == 1 and tg3.sent[0][2]["reply_markup"] == {"remove_keyboard": True} and "chat pribadi" in tg3.sent[0][1]
      and not b3.db.active_sessions(), tg3.sent)
gsay("/start"); gsay("📁 Get File")
check("info tidak diulang (dibatasi per grup)", len(tg3.sent) == 1, len(tg3.sent))
b3.handle({"update_id": 1, "callback_query": {"id": "x", "from": {"id": 77}, "data": "c:whatsapp:MA",
                                              "message": {"message_id": 5, "chat": G}}})
check("tombol dari grup ditolak, tidak ada sesi", tg3.sent and not b3.db.active_sessions() and "pribadi" in tg3.answers[-1][0], tg3.answers)
# hapus spam perintah di grup
tg4 = StubTg(); b4 = Bot(tg4, DB(":memory:"), Prov()); config.GROUP_REPLY = False
for i in (11, 12):
    b4.handle({"update_id": i, "message": {"message_id": i, "from": {"id": 5}, "chat": G, "text": "/start@NUMBERATENKA27bot"}})
check("spam /start@bot di grup dihapus & tidak dibalas", tg4.deleted == [(G["id"], 11), (G["id"], 12)] and not tg4.sent, (tg4.deleted, tg4.sent))
tg5 = StubTg(); tg5.del_fail = True; b5 = Bot(tg5, DB(":memory:"), Prov())
b5.handle({"update_id": 1, "message": {"message_id": 1, "from": {"id": 5}, "chat": G, "text": "/start"}})
b5.handle({"update_id": 2, "message": {"message_id": 2, "from": {"id": 5}, "chat": G, "text": "/start"}})
check("bot bukan admin: gagal hapus tidak crash, tidak dicoba terus & tetap diam", not tg5.sent and b5.group_nodelete, tg5.sent)
config.GROUP_REPLY = True
b3.handle({"update_id": 1, "message": {"from": {"id": 78, "first_name": "P"}, "chat": {"id": 78, "type": "private"}, "text": "/start"}})
check("chat pribadi tetap normal", "Halo" in tg3.sent[-1][1])
b3.handle({"update_id": 1, "message": {"from": {"id": 78}, "chat": {"id": -100222, "type": "channel"}, "text": "/start"}})
check("channel juga tidak dilayani", "chat pribadi" in tg3.sent[-1][1] and tg3.sent[-1][0] == -100222)

print("\nTOTAL GAGAL:", len(fails), fails)
sys.exit(1 if fails else 0)
