"""Uji pengumuman NEW STOCK ADD. Jalankan: python tests/test_stock.py"""
import os
import sys
import time

os.environ.update(PROVIDER="mock", DB_PATH=":memory:", POLL_INTERVAL="0.1", EDIT_INTERVAL="999", IVAS_API_KEY="k")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import config  # noqa: E402
from bot import Bot  # noqa: E402
from db import DB  # noqa: E402
from groupfeed import GroupFeed  # noqa: E402
from ivas import IvasProvider  # noqa: E402
from providers import CompositeProvider, MockProvider  # noqa: E402

fails = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name, "" if cond else f"-> {extra}")
    if not cond:
        fails.append(name)


class Prov(MockProvider):
    stock = {}

    def pool_stock(self):
        return {k: v for k, v in self.stock.items()}


class StubFeed:
    bot_url = "https://t.me/mybot"

    def __init__(self):
        self.posts = []

    def post_text(self, text, markup=None, chats=None):
        self.posts.append((text, markup, chats))

    def push(self, ev):
        pass


class StubTg:
    def send_message(self, *a, **k):
        return {"message_id": 1}


config.STOCK_ANNOUNCE, config.STOCK_CHECK_INTERVAL, config.STOCK_ANNOUNCE_MIN = True, 0, 10
config.STOCK_ANNOUNCE_IDS = [-1005762111434, -1004380365389]


def new(db=None):
    prov, feed = Prov(), StubFeed()
    prov.stock = {}
    return Bot(StubTg(), db or DB(":memory:"), prov, feed), prov, feed


# 1) pengecekan pertama hanya mencatat
bot, prov, feed = new()
bot.post_stock_if_changed()
check("provider belum memuat data → tidak mencatat 'kosong' sebagai acuan", bot.db.get_meta("stock_snapshot") is None)
prov.stock = {("whatsapp", "ID"): ("WHATSAPP", 100)}
bot.post_stock_if_changed()
check("pengecekan pertama: hanya mencatat, tidak mengumumkan", not feed.posts and bot.db.get_meta("stock_snapshot"))

# 2) negara baru + tambahan stok → diumumkan dengan format ZTEX
prov.stock = {("whatsapp", "ID"): ("WHATSAPP", 100), ("whatsapp", "ML"): ("WHATSAPP", 1000), ("whatsapp", "DE"): ("WHATSAPP", 60)}
bot.post_stock_if_changed()
check("2 negara baru → 2 pengumuman, terbesar dulu", len(feed.posts) == 2 and "🇲🇱" in feed.posts[0][0] and "🇩🇪" in feed.posts[1][0], feed.posts)
t, mk, chats = feed.posts[0]
check("format: NEW STOCK ADD 💥 / 🇲🇱 | 📱 WHATSAPP 1.0K NUM / RATE PER OTP 0",
      t == "<b>NEW STOCK ADD</b> 💥\n🇲🇱 | 📱 <b>WHATSAPP 1.0K NUM</b>\n💲 | RATE PER OTP 0", t)
check("tombol hijau Getnumber WHATSAPP → link bot", mk == {"inline_keyboard": [[{"text": "Getnumber WHATSAPP", "url": "https://t.me/mybot", "style": "success"}]]}, mk)
check("tujuan = grup OTP + channel", chats == [-1005762111434, -1004380365389], chats)
check("jumlah di bawah 1000 ditulis apa adanya (60 NUM)", "WHATSAPP 60 NUM" in feed.posts[1][0], feed.posts[1][0])

# 3) tidak diumumkan ulang; tambahan kecil diabaikan; penurunan lalu naik lagi diumumkan
n = len(feed.posts)
bot.post_stock_if_changed()
check("tanpa perubahan → tidak ada pengumuman ulang", len(feed.posts) == n)
prov.stock[("whatsapp", "ID")] = ("WHATSAPP", 105)
bot.post_stock_if_changed()
check("tambahan 5 < minimal 10 → tidak diumumkan", len(feed.posts) == n)
prov.stock[("whatsapp", "ID")] = ("WHATSAPP", 205)
bot.post_stock_if_changed()
check("+100 (105→205) → diumumkan 100 NUM", len(feed.posts) == n + 1 and "WHATSAPP 100 NUM" in feed.posts[-1][0] and "🇮🇩" in feed.posts[-1][0], feed.posts[-1])
prov.stock[("whatsapp", "ID")] = ("WHATSAPP", 50)      # nomor dikembalikan
bot.post_stock_if_changed()
check("stok turun → tidak diumumkan", len(feed.posts) == n + 1)

# 4) restart bot (DB sama) → tidak mengumumkan ulang
fd2 = StubFeed()
b2 = Bot(StubTg(), bot.db, prov, fd2)
b2.post_stock_if_changed()
check("restart → tidak ada pengumuman ganda", not fd2.posts, fd2.posts)

# 5) saklar, tanpa grup, tujuan default
config.STOCK_ANNOUNCE = False
prov.stock[("whatsapp", "BO")] = ("WHATSAPP", 500)
bot.post_stock_if_changed()
check("STOCK_ANNOUNCE=0 → tidak mengumumkan", len(feed.posts) == n + 1)
config.STOCK_ANNOUNCE = True
config.STOCK_ANNOUNCE_IDS = []
bot.post_stock_if_changed()
check("STOCK_ANNOUNCE_IDS kosong → tujuan None (= grup OTP)", feed.posts[-1][2] is None and "🇧🇴" in feed.posts[-1][0], feed.posts[-1])
b3, p3, _ = new(); b3.feed = None; p3.stock = {("whatsapp", "ID"): ("W", 1)}
b3.post_stock_if_changed()
check("tanpa grup OTP → tidak error", True)
bot.feed.bot_url = ""
t, mk = bot.stock_post("whatsapp", "WHATSAPP", "ID", 20)
check("tanpa URL bot → tetap terkirim tanpa tombol", mk is None and "NEW STOCK ADD" in t)

# 6) GroupFeed asli: tujuan khusus + tombol + gaya tombol
class GTg:
    def __init__(self):
        self.sent = []

    def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text, kw))
        return {"message_id": 1}


g = GTg()
gf = GroupFeed(g, [-1001], "https://t.me/mybot", "", interval=0, button_style=False)
gf.start()
mk = {"inline_keyboard": [[{"text": "Getnumber WHATSAPP", "url": "https://t.me/mybot", "style": "success"}]]}
gf.post_text("stok", mk, [-2001, -2002])
gf.post_text("biasa")
for _ in range(60):
    if len(g.sent) >= 3:
        break
    time.sleep(0.05)
check("GroupFeed: tujuan khusus dipakai (bukan grup OTP) dengan tombol", [c for c, _t, _k in g.sent[:2]] == [-2001, -2002] and "reply_markup" in g.sent[0][2], g.sent)
check("GroupFeed: BUTTON_STYLE=0 membuang style", "style" not in g.sent[0][2]["reply_markup"]["inline_keyboard"][0][0], g.sent[0])
check("GroupFeed: teks biasa tetap ke grup siaran tanpa tombol", g.sent[2][0] == -1001 and "reply_markup" not in g.sent[2][2], g.sent)
gf.stop.set()

# 7) IvasProvider.pool_stock = total nomor akun (termasuk yang sedang dipakai); Composite menjumlah
iv = IvasProvider(autostart=False)
iv._pool = [{"digits": "62" + str(i), "iso": "ID", "country": "INDONESIA", "range": ""} for i in range(3)] + [
    {"digits": "49" + str(i), "iso": "DE", "country": "JERMAN", "range": ""} for i in range(2)]
check("Ivas.pool_stock: ID 3, DE 2 untuk layanan whatsapp", iv.pool_stock() == {("whatsapp", "ID"): ("WHATSAPP", 3), ("whatsapp", "DE"): ("WHATSAPP", 2)}, iv.pool_stock())
iv._busy_src = lambda c: {"620", "621", "622"}   # semua nomor ID sedang dipakai → total tidak berubah
check("pool_stock tidak turun saat nomor sedang dipakai/didinginkan", iv.pool_stock()[("whatsapp", "ID")][1] == 3)
check("Composite.pool_stock: Mock/Zenex (tanpa stok tetap) tidak menambah apa pun", CompositeProvider([iv, MockProvider()]).pool_stock() == iv.pool_stock())

# 8) siaran ke chat pribadi pengguna bot
from tgapi import TgError  # noqa: E402


class UTg:
    def __init__(self):
        self.sent, self.fail = [], {}

    def send_message(self, chat_id, text, **kw):
        if chat_id in self.fail:
            raise self.fail[chat_id]
        self.sent.append((chat_id, text, kw))
        return {"message_id": 1}

    def answer_callback(self, *a, **k):
        pass

    def edit_message(self, *a, **k):
        pass


config.BROADCAST_INTERVAL, config.STOCK_ANNOUNCE_USERS, config.ALLOWED_USER_IDS = 0, True, set()
config.STOCK_ANNOUNCE_IDS = [-1004380365389]
utg = UTg()
db8 = DB(":memory:")
prov8, feed8 = Prov(), StubFeed()
b8 = Bot(utg, db8, prov8, feed8)
b8.handle({"update_id": 1, "message": {"chat": {"id": 11, "type": "private"}, "from": {"id": 11}, "text": "hai"}})
b8.handle({"update_id": 2, "callback_query": {"id": "c", "from": {"id": 22}, "data": "zz", "message": {"chat": {"id": 22, "type": "private"}, "message_id": 5}}})
b8.handle({"update_id": 3, "message": {"chat": {"id": -100, "type": "supergroup"}, "from": {"id": 33}, "text": "halo"}})
check("pengguna chat pribadi (pesan & tombol) dicatat, grup tidak", db8.broadcast_users() == [11, 22], db8.broadcast_users())

prov8.stock = {("whatsapp", "ID"): ("WHATSAPP", 100)}
b8.post_stock_if_changed()                       # acuan
prov8.stock = {("whatsapp", "ID"): ("WHATSAPP", 100), ("whatsapp", "CD"): ("WHATSAPP", 100)}
b8.post_stock_if_changed()
for _ in range(100):
    if len(utg.sent) >= 2:
        break
    time.sleep(0.05)
check("pengumuman juga masuk ke bot: 2 pengguna menerima", sorted(c for c, _t, _k in utg.sent) == [11, 22], utg.sent)
c0, t0, k0 = utg.sent[0]
check("isi sama seperti di grup (NEW STOCK ADD, 100 NUM)", "NEW STOCK ADD" in t0 and "WHATSAPP 100 NUM" in t0 and "🇨🇩" in t0, t0)
check("tombol di bot = callback s:whatsapp (buka daftar negara), bukan link", k0["reply_markup"]["inline_keyboard"][0][0].get("callback_data") == "s:whatsapp" and "url" not in k0["reply_markup"]["inline_keyboard"][0][0], k0)
check("grup/channel tetap dapat (link ke bot)", feed8.posts and feed8.posts[-1][1]["inline_keyboard"][0][0].get("url"), feed8.posts[-1:])

# pengguna yang memblokir bot ditandai, tidak diulang; kembali aktif bila memakai bot lagi
utg.fail[22] = TgError("Forbidden: bot was blocked by the user", 403)
utg.sent.clear()
b8._broadcast_send("tes", None)
check("403 (diblokir) → pengguna ditandai & tidak error", db8.broadcast_users() == [11] and [c for c, _t, _k in utg.sent] == [11])
utg.fail.clear(); utg.sent.clear()
b8._broadcast_send("tes2", None)
check("pengguna terblokir tidak dikirimi lagi", [c for c, _t, _k in utg.sent] == [11])
b8.seen.clear()
b8.handle({"update_id": 4, "message": {"chat": {"id": 22, "type": "private"}, "from": {"id": 22}, "text": "/start"}})
check("pengguna kembali memakai bot → aktif lagi", db8.broadcast_users() == [11, 22])

# flood control: retry sekali
n_before = len(utg.sent)
orig = utg.send_message
state = {"n": 0}
def flaky(chat_id, text, **kw):
    if chat_id == 11 and state["n"] == 0:
        state["n"] += 1
        raise TgError("Too Many Requests", 429, 1)
    return orig(chat_id, text, **kw)
utg.send_message = flaky
b8._broadcast_send("tes3", None)
check("429 retry_after → dicoba ulang sekali dan terkirim", any(c == 11 and t == "tes3" for c, t, _k in utg.sent[n_before:]), utg.sent[n_before:])

# ALLOWED_USER_IDS membatasi siaran; STOCK_ANNOUNCE_USERS=0 mematikan
config.ALLOWED_USER_IDS = {22}
utg2 = UTg(); b8.tg = utg2
b8._broadcast_send("x", None)
check("ALLOWED_USER_IDS: siaran hanya ke yang diizinkan", [c for c, _t, _k in utg2.sent] == [22], utg2.sent)
config.ALLOWED_USER_IDS = set()
config.STOCK_ANNOUNCE_USERS = False
prov8.stock[("whatsapp", "BO")] = ("WHATSAPP", 300)
utg2.sent.clear(); b8.post_stock_if_changed(); time.sleep(0.3)
check("STOCK_ANNOUNCE_USERS=0 → hanya grup/channel", not utg2.sent and "🇧🇴" in feed8.posts[-1][0])

# migrasi: pengguna lama dikenali dari riwayat sesi di bot.db lama
import sqlite3, tempfile  # noqa: E402
tmp = os.path.join(tempfile.mkdtemp(), "old.db")
c = sqlite3.connect(tmp)
c.executescript("""CREATE TABLE sessions(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,chat_id INTEGER NOT NULL,message_id INTEGER,
service TEXT NOT NULL,country TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'active',created_at REAL NOT NULL,expires_at REAL NOT NULL);
INSERT INTO sessions(user_id,chat_id,service,country,created_at,expires_at) VALUES(5,5,'whatsapp','ID',1,2),(5,5,'whatsapp','ID',3,4),(9,9,'whatsapp','DE',1,2),(7,-100,'whatsapp','DE',1,2);""")
c.commit(); c.close()
check("bot.db lama: pengguna chat pribadi dari riwayat sesi dikenali (5, 9), grup tidak", DB(tmp).broadcast_users() == [5, 9])

print("\nTOTAL GAGAL:", len(fails), fails)
sys.exit(1 if fails else 0)
