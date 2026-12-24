"""Update diproses paralel antar pengguna (tidak saling menunggu), tetap berurutan untuk pengguna yang sama."""
import os, sys, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import config  # noqa: E402
config.PROVIDER = "mock"
from bot import Bot  # noqa: E402
from db import DB  # noqa: E402
from providers import MockProvider  # noqa: E402
fails = []
def check(n, c, e=""):
    print(("PASS " if c else "FAIL ") + n, "" if c else f"-> {e}")
    if not c: fails.append(n)
class Tg:
    def __init__(self): self.sent, self.lock = [], threading.Lock()
    def send_message(self, chat_id, text, **kw):
        with self.lock: self.sent.append((chat_id, text, time.time()))
        return {"message_id": len(self.sent)}
    def edit_message(self, *a, **k): pass
    def answer_callback(self, *a, **k): pass
    def call(self, *a, **k): return True
log, slow_lock = [], threading.Lock()
class Slow(MockProvider):
    def services(self):
        if getattr(threading.current_thread(), "name", "").startswith("upd") and SLOW.is_set():
            time.sleep(1.5)
        return super().services()
SLOW = threading.Event()
tg = Tg(); b = Bot(tg, DB(":memory:"), Slow())
def msg(uid, text, i): return {"update_id": i, "message": {"message_id": i, "from": {"id": uid, "first_name": "U"}, "chat": {"id": uid, "type": "private"}, "text": text}}
t0 = time.time()
SLOW.set()
b.dispatch(msg(1, "📱 Get Number", 1))   # pengguna 1 lambat (provider 1,5 dtk)
time.sleep(0.1)
b.dispatch(msg(2, "/start", 2))          # pengguna 2 harus langsung dilayani
time.sleep(0.5)
got2 = [s for s in tg.sent if s[0] == 2]
check("pengguna 2 dilayani saat pengguna 1 masih menunggu provider", bool(got2) and got2[0][2] - t0 < 1.0, tg.sent)
time.sleep(1.5)
check("pengguna 1 akhirnya dapat jawabannya juga", any(s[0] == 1 for s in tg.sent), tg.sent)
# urutan per pengguna
SLOW.clear(); order = []
orig = b.handle
def h(upd):
    time.sleep(0.05 if upd["update_id"] % 2 else 0.0); order.append(upd["update_id"]); orig(upd)
b.handle = h
for i in range(10, 16): b.dispatch(msg(3, "/start", i))
time.sleep(1.0)
check("pesan satu pengguna diproses berurutan (FIFO)", order == list(range(10, 16)), order)
sys.exit(1 if fails else 0)
