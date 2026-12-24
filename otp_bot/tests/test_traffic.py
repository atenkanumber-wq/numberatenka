"""Uji Live Traffic gaya ZTEX. Jalankan: python tests/test_traffic.py"""
import os
import sys

os.environ.update(PROVIDER="mock", DB_PATH=":memory:", POLL_INTERVAL="0.1", EDIT_INTERVAL="999")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import config  # noqa: E402
from bot import Bot, country_label  # noqa: E402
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


class Prov(MockProvider):
    otps = {}
    feed = None

    def poll(self, refs):
        return {r: c for r, c in self.otps.items() if r in refs}

    def live_feed(self, limit=10):
        return self.feed


def new_bot():
    tg, prov = StubTg(), Prov()
    return Bot(tg, DB(":memory:"), prov), tg, prov


def add_otps(bot, country, count, old=False, start_idx=0):
    sid = bot.db.create_session(1, 1, "whatsapp", country, 30)
    bot.db.add_numbers(sid, [(f"+{country}{start_idx + i:05d}", f"{country}{start_idx + i}") for i in range(count)])
    for n in bot.db.active_numbers(sid):
        bot.db.set_otp(n["id"], "123456")
        if old:  # OTP jam sebelumnya
            with bot.db.lock, bot.db.conn:
                bot.db.conn.execute("UPDATE numbers SET otp_at=? WHERE id=?", (bot.hour_start() - 30, n["id"]))


# 1) peringkat + persen, jam lalu tidak dihitung
bot, tg, prov = new_bot()
add_otps(bot, "EG", 4); add_otps(bot, "BF", 3); add_otps(bot, "MA", 2); add_otps(bot, "ML", 1)
add_otps(bot, "GB", 5, old=True)
bot.live_traffic(1, {"id": 1})
t = tg.sent[-1][1]
lines = t.split("\n")
check("judul 📶 LIVE TRAFFIC 🔥", lines[0] == "📶 <b>LIVE TRAFFIC</b> 🔥", lines[0])
check("peringkat 1: Mesir 4 SMS (40.0%)", "1. 🇪🇬 MESIR — 4 SMS (40.0%)" in t, t)
check("peringkat 2-4 berurutan dengan persen", "2. 🇧🇫 BURKINA FASO — 3 SMS (30.0%)" in t and "3. 🇲🇦 MAROKO — 2 SMS (20.0%)" in t
      and "4. 🇲🇱 MALI — 1 SMS (10.0%)" in t, t)
check("OTP jam sebelumnya (GB) tidak dihitung", "INGGRIS" not in t and "50.0%" not in t, t)
check("catatan reset tiap jam", t.rstrip().endswith("<i>(Traffic direset otomatis setiap jam)</i>"), t)

# 2) kosong
bot2, tg2, _ = new_bot()
bot2.live_traffic(1, {"id": 1})
check("belum ada OTP → pesan kosong tetap berformat", "LIVE TRAFFIC" in tg2.sent[-1][1] and "Belum ada OTP masuk jam ini" in tg2.sent[-1][1], tg2.sent[-1][1])

# 3) OTP yang masuk lewat bot langsung terhitung (alur nyata: sesi → poll → Live Traffic)
bot3, tg3, prov3 = new_bot()
bot3.start_session(5, 5, "whatsapp", "MA")
num = bot3.db.active_numbers(bot3.db.active_session_of(5)["id"])[0]
prov3.otps = {num["ref"]: "778899"}
bot3.watch_once()
bot3.live_traffic(5, {"id": 5})
check("OTP baru masuk bot → muncul di Live Traffic (100%)", "1. 🇲🇦 MAROKO — 1 SMS (100.0%)" in tg3.sent[-1][1], tg3.sent[-1][1])

# 4) persen dibulatkan 1 desimal, dihitung dari total semua negara; hanya 10 teratas ditampilkan
bot4, tg4, _ = new_bot()
for i, cc in enumerate(["EG", "BF", "MA", "ML", "ID", "DE", "BO", "TG", "MG", "ER", "GW", "MV"]):
    add_otps(bot4, cc, 1 if i else 2, start_idx=i * 10)
bot4.live_traffic(1, {"id": 1})
t4 = tg4.sent[-1][1]
check("maks 10 baris peringkat", t4.count("SMS (") == 10, t4)
check("persen dari total 13 OTP: 2/13 = 15.4%", "15.4%" in t4 and "7.7%" in t4, t4)

# 5) sumber 'network' (feed publik provider)
import time  # noqa: E402
bot5, tg5, prov5 = new_bot()
now = time.time()
prov5.feed = [
    {"time": now, "service": "WHATSAPP", "country_iso": "CI", "country": "PANTAI GADING", "number": "+225017XXX"},
    {"time": now, "service": "TIKTOK", "country_iso": "ER", "country": "ERITREA", "number": "+291755XXX"},
    {"time": now, "service": "TIKTOK", "country_iso": "ER", "country": "ERITREA", "number": "+291757XXX"},
    {"time": bot5.hour_start() - 60, "service": "META", "country_iso": "MA", "country": "MAROKO", "number": "+212616XXX"},
    {"time": now, "service": "FACEBOOK", "country_iso": "", "country": "GUINEA", "number": "+224655XXX"},
]
config.TRAFFIC_SOURCE = "network"
bot5.live_traffic(1, {"id": 1})
t5 = tg5.sent[-1][1]
check("network: hitung dari feed jam ini", "1. 🇪🇷 ERITREA — 2 SMS (50.0%)" in t5 and "PANTAI GADING — 1 SMS (25.0%)" in t5 and "MAROKO" not in t5, t5)
check("network: negara tanpa ISO tetap tampil (🌐)", "🌐 GUINEA — 1 SMS (25.0%)" in t5, t5)
prov5.feed = None  # feed gagal
bot5.live_traffic(1, {"id": 1})
check("network: feed gagal → pesan kosong, tidak crash", "Belum ada OTP masuk jam ini" in tg5.sent[-1][1])
config.TRAFFIC_SOURCE = "bot"

# 6) label negara
check("label: kode tak dikenal P261 → +261, ISO → nama", country_label("P261") == "+261" and country_label("ID") == "INDONESIA"
      and country_label("PE") == "PERU")

# 7) posting otomatis tiap jam ke grup OTP
import threading  # noqa: E402
from groupfeed import GroupFeed  # noqa: E402


class StubFeed:
    def __init__(self):
        self.texts = []

    def post_text(self, text, markup=None, chats=None):
        self.texts.append(text)
        self.chats = chats

    def push(self, ev):
        pass


config.TRAFFIC_HOURLY, config.TRAFFIC_POST_MINUTE = True, 0   # 0 = langsung jatuh tempo (untuk tes)
bot7, tg7, prov7 = new_bot()
fd = StubFeed(); bot7.feed = fd
add_otps(bot7, "EG", 3, old=True); add_otps(bot7, "MA", 1, old=True)   # jam sebelumnya → harus diposting
add_otps(bot7, "GB", 9)                                                 # jam ini → belum boleh masuk
bot7.post_traffic_if_due()
check("jam yang baru selesai diposting 1x", len(fd.texts) == 1, fd.texts)
t7 = fd.texts[0] if fd.texts else ""
check("isi: peringkat jam lalu + rentang jam, tanpa data jam ini",
      "1. 🇪🇬 MESIR — 3 SMS (75.0%)" in t7 and "2. 🇲🇦 MAROKO — 1 SMS (25.0%)" in t7 and "INGGRIS" not in t7 and "🕐" in t7, t7)
import re  # noqa: E402
m = re.search(r"🕐 (\d\d):(\d\d) – (\d\d):(\d\d)", t7)
check("rentang tepat 1 jam, mulai menit :00", m and m.group(2) == "00" and m.group(4) == "00" and (int(m.group(3)) - int(m.group(1))) % 24 == 1, t7)
bot7.post_traffic_if_due(); bot7.post_traffic_if_due()
check("tidak diposting ulang pada jam yang sama", len(fd.texts) == 1, len(fd.texts))
fd2 = StubFeed()
bot7b = Bot(StubTg(), bot7.db, Prov(), fd2)   # simulasi restart: DB sama, instance baru
bot7b.post_traffic_if_due()
check("setelah restart tidak ada postingan ganda (penanda di DB)", not fd2.texts, fd2.texts)

# jam sepi: tidak diposting, tapi tidak dicek ulang terus-menerus
bot8, _, _ = new_bot(); fd8 = StubFeed(); bot8.feed = fd8
bot8.post_traffic_if_due()
check("jam tanpa OTP dilewati (tidak ada pesan kosong)", not fd8.texts and float(bot8.db.get_meta("traffic_posted", 0)) > 0)

# belum menit ke-N / fitur mati / tanpa grup
bot9, _, _ = new_bot(); fd9 = StubFeed(); bot9.feed = fd9
add_otps(bot9, "EG", 2, old=True)
config.TRAFFIC_POST_MINUTE = 60
bot9.post_traffic_if_due()
check("belum waktunya (sebelum menit ke-N) → belum diposting", not fd9.texts)
config.TRAFFIC_POST_MINUTE = 0; config.TRAFFIC_HOURLY = False
bot9.post_traffic_if_due()
check("TRAFFIC_HOURLY=0 → tidak diposting", not fd9.texts)
config.TRAFFIC_HOURLY = True; bot9.feed = None
bot9.post_traffic_if_due()
check("tanpa grup OTP → tidak error, tidak diposting", True)
bot9.feed = fd9
bot9.post_traffic_if_due()
check("menyala lagi → diposting", len(fd9.texts) == 1)
config.TRAFFIC_HOURLY = False

# 8) lewat GroupFeed asli: teks terkirim ke semua grup, tanpa tombol, dengan batas laju
class GTg:
    def __init__(self):
        self.sent = []

    def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text, kw))
        return {"message_id": 1}


gtg = GTg()
gf = GroupFeed(gtg, [-1001, -1002], interval=0)
gf.start()
gf.post_text("📶 tes")
for _ in range(50):
    if len(gtg.sent) >= 2:
        break
    time.sleep(0.05)
check("GroupFeed.post_text → terkirim ke tiap grup tanpa reply_markup",
      [(c, t) for c, t, _k in gtg.sent] == [(-1001, "📶 tes"), (-1002, "📶 tes")] and all("reply_markup" not in k for _c, _t, k in gtg.sent), gtg.sent)
gf.stop.set()

# 9) Live Traffic per jam juga ke chat pribadi pengguna bot
config.TRAFFIC_HOURLY, config.TRAFFIC_POST_MINUTE, config.TRAFFIC_HOURLY_USERS = True, 0, True
bot10, tg10, _ = new_bot(); fd10 = StubFeed(); bot10.feed = fd10
sent_b = []
bot10.broadcast = lambda text, markup=None: sent_b.append(text)
add_otps(bot10, "EG", 2, old=True)
bot10.post_traffic_if_due()
check("per jam: grup OTP DAN pengguna bot sama-sama dapat (teks sama)", len(fd10.texts) == 1 and sent_b == fd10.texts, (fd10.texts, sent_b))
bot10.post_traffic_if_due()
check("tidak dikirim ulang di jam yang sama", len(sent_b) == 1)
bot11, _, _ = new_bot(); bot11.feed = None
sent_c = []
bot11.broadcast = lambda text, markup=None: sent_c.append(text)
add_otps(bot11, "MA", 1, old=True)
bot11.post_traffic_if_due()
check("tanpa grup OTP tetap bisa ke pengguna bot", len(sent_c) == 1, sent_c)
config.TRAFFIC_HOURLY_USERS = False
bot12, _, _ = new_bot(); fd12 = StubFeed(); bot12.feed = fd12
sent_d = []
bot12.broadcast = lambda text, markup=None: sent_d.append(text)
add_otps(bot12, "EG", 1, old=True)
bot12.post_traffic_if_due()
check("TRAFFIC_HOURLY_USERS=0 → hanya grup", len(fd12.texts) == 1 and not sent_d)
config.TRAFFIC_HOURLY = False

# 10) mode daily: akumulasi sejak 00:00, reset tengah malam, diposting tiap jam ke grup OTP + diskusi + bot
config.TRAFFIC_RESET, config.TRAFFIC_HOURLY, config.TRAFFIC_POST_MINUTE, config.TRAFFIC_HOURLY_USERS = "daily", True, 0, True
config.TRAFFIC_POST_IDS = [-1005762111434, -1005940010868]


def stamp(bot, country, ts, n=1, start_idx=0):
    add_otps(bot, country, n, start_idx=start_idx)
    with bot.db.lock, bot.db.conn:
        bot.db.conn.execute("UPDATE numbers SET otp_at=? WHERE number LIKE ?", (ts, f"+{country}%"))


botd, tgd, _ = new_bot()
D = botd.day_start()            # 00:00 hari ini
Y = D - 86400                   # 00:00 kemarin
stamp(botd, "EG", D + 1, 3)                 # hari ini
stamp(botd, "MA", Y + 23 * 3600, 5, 100)    # kemarin → tidak dihitung hari ini
botd.live_traffic(1, {"id": 1})
td = tgd.sent[-1][1]
check("daily: Live Traffic = akumulasi sejak 00:00 hari ini (kemarin tidak dihitung)", "1. 🇪🇬 MESIR — 3 SMS (100.0%)" in td and "MAROKO" not in td, td)
check("daily: judul rentang '00:00 – sekarang' + tanggal & catatan reset jam 00:00", "🕐 00:00 – sekarang" in td and td.rstrip().endswith("<i>(Traffic direset otomatis setiap jam 00:00)</i>"), td)
botd2, tgd2, _ = new_bot()
botd2.live_traffic(1, {"id": 1})
check("daily: kosong → 'Belum ada OTP masuk hari ini.'", "Belum ada OTP masuk hari ini." in tgd2.sent[-1][1], tgd2.sent[-1][1])

# posting otomatis: tengah hari = total hari itu sampai jam tsb
orig_hs = None


def run_at(bot, cur):
    """Jalankan post_traffic_if_due seolah-olah jam bulat sekarang = cur."""
    real = bot.hour_start
    bot.hour_start = lambda ts=None: cur if ts is None else real(ts)
    sent = []
    bot.broadcast = lambda text, markup=None: sent.append(text)
    bot.post_traffic_if_due()
    bot.hour_start = real
    return sent


bota, tga, _ = new_bot(); fda = StubFeed(); bota.feed = fda
stamp(bota, "EG", Y + 3600, 2)              # kemarin 01:00
stamp(bota, "BF", Y + 3 * 3600 + 1800, 1, 50)  # kemarin 03:30
stamp(bota, "MA", Y + 5 * 3600, 4, 100)     # kemarin 05:00 → setelah jam ini
stamp(bota, "GB", Y - 3600, 9, 200)         # hari sebelumnya 23:00 → bukan hari itu
ua = run_at(bota, Y + 4 * 3600)             # posting pukul 04:05 kemarin
ta = fda.texts[0] if fda.texts else ""
check("daily 04:05: total hari itu 00:00–04:00 (EG 2, BF 1), MA/GB tidak ikut",
      "1. 🇪🇬 MESIR — 2 SMS (66.7%)" in ta and "2. 🇧🇫 BURKINA FASO — 1 SMS (33.3%)" in ta and "MAROKO" not in ta and "INGGRIS" not in ta, ta)
check("daily: rentang '00:00 – 04:00' dengan tanggal", "🕐 00:00 – 04:00 • " in ta, ta)
check("daily: ke grup OTP + grup diskusi (tujuan khusus) DAN pengguna bot, teks sama", fda.chats == [-1005762111434, -1005940010868] and ua == fda.texts, (fda.chats, ua))
run_at(bota, Y + 4 * 3600)
check("daily: tidak diposting ulang pada jam yang sama", len(fda.texts) == 1)
# jam berikutnya: total bertambah (MA 05:00 ikut) → akumulasi, bukan reset
fda.texts.clear()
run_at(bota, Y + 6 * 3600)
tb = fda.texts[0] if fda.texts else ""
check("daily 06:05: akumulasi bertambah (MA 4 ikut), tidak direset per jam", "1. 🇲🇦 MAROKO — 4 SMS (57.1%)" in tb and "🇪🇬 MESIR — 2 SMS (28.6%)" in tb and "00:00 – 06:00" in tb, tb)
# tengah malam: rekap penuh kemarin
fda.texts.clear()
run_at(bota, D)
tc = fda.texts[0] if fda.texts else ""
check("daily 00:05: rekap penuh hari kemarin '00:00 – 24:00' (total 7), data hari sebelumnya tidak ikut",
      "00:00 – 24:00" in tc and "MAROKO — 4 SMS" in tc and "MESIR — 2 SMS" in tc and "BURKINA FASO — 1 SMS" in tc and "INGGRIS" not in tc, tc)
# tanpa tujuan khusus → None (= grup OTP)
config.TRAFFIC_POST_IDS = []
botb, _, _ = new_bot(); fdb = StubFeed(); botb.feed = fdb
stamp(botb, "EG", Y + 3600, 1)
run_at(botb, Y + 2 * 3600)
check("TRAFFIC_POST_IDS kosong → tujuan None (grup OTP)", fdb.texts and fdb.chats is None, getattr(fdb, "chats", "?"))
# 11) tiap 2 jam (hanya jam genap), daily dan hourly
config.TRAFFIC_EVERY_HOURS, config.TRAFFIC_POST_IDS = 2, []
bote, _, _ = new_bot(); fde = StubFeed(); bote.feed = fde
stamp(bote, "EG", Y + 2 * 3600 + 600, 3)     # 02:10 kemarin
stamp(bote, "MA", Y + 3 * 3600 + 600, 2, 50)  # 03:10 kemarin
run_at(bote, Y + 3 * 3600)
check("tiap 2 jam: jam ganjil (03:05) tidak diposting", not fde.texts, fde.texts)
run_at(bote, Y + 4 * 3600)
te = fde.texts[0] if fde.texts else ""
check("tiap 2 jam, daily: jam genap (04:05) diposting, total 00:00–04:00", "00:00 – 04:00" in te and "MESIR — 3 SMS" in te and "MAROKO — 2 SMS" in te, te)
run_at(bote, Y + 5 * 3600)
check("tiap 2 jam: 05:05 tidak diposting lagi", len(fde.texts) == 1)
run_at(bote, Y + 6 * 3600)
check("tiap 2 jam: 06:05 diposting (akumulasi)", len(fde.texts) == 2)
config.TRAFFIC_RESET = "hourly"
botf, _, _ = new_bot(); fdf = StubFeed(); botf.feed = fdf
stamp(botf, "EG", Y + 1 * 3600 + 600, 1)     # 01:10 → di luar jendela 02:00–04:00
stamp(botf, "BF", Y + 2 * 3600 + 600, 2, 50) # 02:10
stamp(botf, "ML", Y + 3 * 3600 + 600, 1, 80) # 03:10
run_at(botf, Y + 4 * 3600)
tf = fdf.texts[0] if fdf.texts else ""
check("tiap 2 jam, hourly: rangkuman 2 jam terakhir (02:00–04:00), jam sebelumnya tidak ikut",
      "02:00 – 04:00" in tf and "BURKINA FASO — 2 SMS" in tf and "MALI — 1 SMS" in tf and "MESIR" not in tf, tf)
config.TRAFFIC_EVERY_HOURS = 1
config.TRAFFIC_RESET, config.TRAFFIC_HOURLY, config.TRAFFIC_HOURLY_USERS, config.TRAFFIC_POST_MINUTE = "hourly", False, False, 5

print("\nTOTAL GAGAL:", len(fails), fails)
sys.exit(1 if fails else 0)
