"""Alat operasional bot: cadangan database, statistik dashboard, pembatas permintaan, jadwal siaran. Berdiri sendiri (tidak mengimpor bot.py) supaya mudah diuji."""
import json
import logging
import os
import re
import sqlite3
import tempfile
import threading
import time
import zipfile
from collections import deque
from decimal import Decimal, InvalidOperation
from datetime import datetime

log = logging.getLogger("bot")


# ------------------------------------------------------------------ cadangan database
def _copy_sqlite(src: str, dst: str):
    """Salin database SQLite yang sedang dipakai dengan cara aman (API backup SQLite, bukan salin file mentah)."""
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=30)
    try:
        d = sqlite3.connect(dst)
        try:
            s.backup(d)
        finally:
            d.close()
    finally:
        s.close()


def make_backup(paths, dest_dir: str, keep: int, now: float | None = None) -> str | None:
    """Buat satu file zip berisi salinan semua database di `paths` yang ada. Simpan hanya `keep` zip terbaru.
    Mengembalikan path zip, atau None bila tidak ada database yang bisa disalin."""
    os.makedirs(dest_dir, exist_ok=True)
    stamp = datetime.fromtimestamp(now or time.time()).strftime("%Y%m%d-%H%M%S")
    out = os.path.join(dest_dir, f"cadangan-{stamp}.zip")
    tmp = tempfile.mkdtemp(prefix="bk_", dir=dest_dir)
    added = 0
    try:
        with zipfile.ZipFile(out + ".part", "w", zipfile.ZIP_DEFLATED) as z:
            for p in paths:
                if not p or not os.path.isfile(p):
                    continue
                name = os.path.basename(p)
                tmp_db = os.path.join(tmp, name)
                _copy_sqlite(p, tmp_db)
                z.write(tmp_db, name)
                added += 1
        if not added:
            os.remove(out + ".part")
            return None
        os.replace(out + ".part", out)
    finally:
        for f in os.listdir(tmp):
            try:
                os.remove(os.path.join(tmp, f))
            except OSError:
                pass
        try:
            os.rmdir(tmp)
        except OSError:
            pass
    prune_backups(dest_dir, keep)
    return out


def prune_backups(dest_dir: str, keep: int):
    files = sorted(f for f in os.listdir(dest_dir) if re.fullmatch(r"cadangan-\d{8}-\d{6}\.zip", f))
    for f in files[:-max(1, int(keep))]:
        try:
            os.remove(os.path.join(dest_dir, f))
        except OSError:
            pass


def list_backups(dest_dir: str):
    if not os.path.isdir(dest_dir):
        return []
    return sorted(f for f in os.listdir(dest_dir) if re.fullmatch(r"cadangan-\d{8}-\d{6}\.zip", f))


# ------------------------------------------------------------------ statistik dashboard
def day_start(ts: float | None = None, tz=None) -> float:
    dt = datetime.fromtimestamp(ts or time.time(), tz)
    return dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def dashboard_stats(db, now: float | None = None, tz=None) -> dict:
    """Angka ringkas untuk owner: pengguna, OTP, sesi, negara teratas. Hanya membaca database."""
    now = now or time.time()
    t0 = day_start(now, tz)
    with db.lock:
        q = lambda sql, *a: db.conn.execute(sql, a).fetchone()[0] or 0
        st = {
            "users_total": q("SELECT COUNT(*) FROM users"),
            "users_blocked": q("SELECT COUNT(*) FROM users WHERE blocked=1"),
            "users_new_today": q("SELECT COUNT(*) FROM users WHERE first_seen>=?", t0),
            "users_active_24h": q("SELECT COUNT(*) FROM users WHERE last_seen>=?", now - 86400),
            "users_active_7d": q("SELECT COUNT(*) FROM users WHERE last_seen>=?", now - 7 * 86400),
            "otp_today": q("SELECT COUNT(*) FROM numbers WHERE otp_at>=?", t0),
            "otp_24h": q("SELECT COUNT(*) FROM numbers WHERE otp_at>=?", now - 86400),
            "otp_7d": q("SELECT COUNT(*) FROM numbers WHERE otp_at>=?", now - 7 * 86400),
            "sessions_today": q("SELECT COUNT(*) FROM sessions WHERE kind='live' AND created_at>=?", t0),
            "sessions_ok_today": q(
                "SELECT COUNT(*) FROM sessions s WHERE s.kind='live' AND s.created_at>=? "
                "AND EXISTS(SELECT 1 FROM numbers n WHERE n.session_id=s.id AND n.otp IS NOT NULL)", t0),
            "sessions_active": q("SELECT COUNT(*) FROM sessions WHERE status='active'"),
            "waiting": q("SELECT COUNT(*) FROM numbers n JOIN sessions s ON s.id=n.session_id "
                         "WHERE s.status='active' AND n.active=1 AND n.otp IS NULL"),
            "bad_24h": q("SELECT COUNT(*) FROM bad_numbers WHERE reported_at>=?", now - 86400),
        }
        st["top_countries"] = [(r[0], r[1]) for r in db.conn.execute(
            "SELECT s.country, COUNT(*) c FROM numbers n JOIN sessions s ON s.id=n.session_id "
            "WHERE n.otp IS NOT NULL AND n.otp_at>=? GROUP BY s.country ORDER BY c DESC LIMIT 5", (t0,))]
        st["top_services"] = [(r[0], r[1]) for r in db.conn.execute(
            "SELECT s.service, COUNT(*) c FROM numbers n JOIN sessions s ON s.id=n.session_id "
            "WHERE n.otp IS NOT NULL AND n.otp_at>=? GROUP BY s.service ORDER BY c DESC LIMIT 5", (t0,))]
        st["by_hour"] = {int(r[0]): r[1] for r in db.conn.execute(
            "SELECT CAST((otp_at-?)/3600 AS INTEGER) h, COUNT(*) FROM numbers WHERE otp_at>=? GROUP BY h", (t0, t0))}
    return st


def active_chat_ids(db, since: float):
    """chat_id pengguna yang belum memblokir bot dan terakhir aktif sejak `since` (untuk siaran bertarget)."""
    with db.lock:
        return [r[0] for r in db.conn.execute(
            "SELECT chat_id FROM users WHERE blocked=0 AND last_seen>=? ORDER BY user_id", (since,))]


def pct_text(a, b):
    return f"{a * 100 / b:.0f}%" if b else "-"


def format_dashboard(st: dict, esc=lambda s: s, name_of=lambda s, c: c, stock_lines=None, title="DASHBOARD OWNER", now=None) -> str:
    now = now or datetime.now()
    lines = [f"📊 <b>{title}</b>", f"{now:%d/%m/%Y %H:%M}", "",
             "<b>Pengguna</b>",
             f"• Total: {st['users_total']} (terblokir {st['users_blocked']})",
             f"• Baru hari ini: {st['users_new_today']}",
             f"• Aktif 24 jam: {st['users_active_24h']} • 7 hari: {st['users_active_7d']}", "",
             "<b>OTP</b>",
             f"• Hari ini: {st['otp_today']} • 24 jam: {st['otp_24h']} • 7 hari: {st['otp_7d']}",
             f"• Sesi Get Number hari ini: {st['sessions_today']} (berhasil dapat OTP {pct_text(st['sessions_ok_today'], st['sessions_today'])})",
             f"• Sekarang: {st['sessions_active']} sesi aktif, {st['waiting']} nomor menunggu OTP",
             f"• Nomor dilaporkan bermasalah (24 jam): {st['bad_24h']}"]
    if st["top_countries"]:
        lines += ["", "<b>Negara teratas hari ini</b>"]
        lines += [f"• {esc(name_of('', c))}: {n} OTP" for c, n in st["top_countries"]]
    if st["top_services"]:
        lines += ["", "<b>Layanan teratas hari ini</b>"]
        lines += [f"• {esc(s)}: {n} OTP" for s, n in st["top_services"]]
    if stock_lines:
        lines += ["", "<b>Stok</b>"] + [f"• {x}" for x in stock_lines]
    return "\n".join(lines)


# ------------------------------------------------------------------ pembatas permintaan nomor
class AbuseLimiter:
    """Batas permintaan nomor per pengguna: lebih dari `max_req` permintaan dalam `window` detik → ditahan `cooldown` detik.
    Peringatan ke owner dibatasi satu kali per pengguna tiap `notify_every` detik."""

    def __init__(self, max_req=20, window=600, cooldown=300, notify_every=3600):
        self.max_req, self.window, self.cooldown, self.notify_every = int(max_req), float(window), float(cooldown), float(notify_every)
        self._hits: dict[int, deque] = {}
        self._until: dict[int, float] = {}
        self._notified: dict[int, float] = {}
        self._lock = threading.Lock()

    def check(self, uid, now: float | None = None):
        """Catat satu permintaan. Mengembalikan (diizinkan, sisa_tunggu_detik, perlu_beri_tahu_owner, jumlah_permintaan)."""
        now = now or time.time()
        if self.max_req <= 0:
            return True, 0, False, 0
        with self._lock:
            until = self._until.get(uid, 0)
            if now < until:
                return False, int(until - now) + 1, False, len(self._hits.get(uid, ()))
            dq = self._hits.setdefault(uid, deque())
            while dq and now - dq[0] > self.window:
                dq.popleft()
            dq.append(now)
            if len(dq) > self.max_req:
                self._until[uid] = now + self.cooldown
                n = len(dq)
                dq.clear()
                notify = uid not in self._notified or now - self._notified[uid] >= self.notify_every
                if notify:
                    self._notified[uid] = now
                return False, int(self.cooldown), notify, n
            return True, 0, False, len(dq)

    def forget_old(self, now: float | None = None):
        now = now or time.time()
        with self._lock:
            for uid in [u for u, dq in self._hits.items() if not dq or now - dq[-1] > self.window]:
                self._hits.pop(uid, None)
            for uid in [u for u, t in self._until.items() if t < now]:
                self._until.pop(uid, None)


# ------------------------------------------------------------------ siaran terjadwal (disimpan di tabel meta)
SCHED_KEY = "sched_bc"


def parse_clock(arg: str, tz=None, now: float | None = None):
    """'20:30' → timestamp berikutnya jam itu (hari ini bila belum lewat, selain itu besok).
    'DD/MM HH:MM' → tanggal itu (tahun ini, atau tahun depan bila sudah lewat). Mengembalikan None bila format salah."""
    now = now or time.time()
    cur = datetime.fromtimestamp(now, tz)
    m = re.fullmatch(r"(\d{1,2})[:.](\d{2})", arg.strip())
    if m:
        h, mi = int(m.group(1)), int(m.group(2))
        if h > 23 or mi > 59:
            return None
        t = cur.replace(hour=h, minute=mi, second=0, microsecond=0)
        ts = t.timestamp()
        return ts if ts > now else ts + 86400
    m = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})\s+(\d{1,2})[:.](\d{2})", arg.strip())
    if m:
        d, mo, h, mi = map(int, m.groups())
        try:
            t = cur.replace(month=mo, day=d, hour=h, minute=mi, second=0, microsecond=0)
        except ValueError:
            return None
        ts = t.timestamp()
        if ts <= now:
            try:
                ts = t.replace(year=t.year + 1).timestamp()
            except ValueError:
                return None
        return ts
    return None


def load_schedule(db) -> list:
    try:
        v = json.loads(db.get_meta(SCHED_KEY, "[]") or "[]")
        return v if isinstance(v, list) else []
    except Exception:
        return []


def save_schedule(db, items: list):
    db.set_meta(SCHED_KEY, json.dumps(items, ensure_ascii=False))


def add_schedule(db, when: float, payload, target: str, owner_chat: int) -> int:
    items = load_schedule(db)
    nid = max([int(i.get("id", 0)) for i in items] or [0]) + 1
    items.append({"id": nid, "at": when, "payload": payload, "target": target, "chat": owner_chat})
    save_schedule(db, items)
    return nid


def cancel_schedule(db, sid: int) -> bool:
    items = load_schedule(db)
    keep = [i for i in items if int(i.get("id", 0)) != int(sid)]
    if len(keep) == len(items):
        return False
    save_schedule(db, keep)
    return True


def pop_due(db, now: float | None = None) -> list:
    """Ambil jadwal yang sudah tiba waktunya dan hapus dari daftar (agar tidak terkirim dua kali)."""
    now = now or time.time()
    items = load_schedule(db)
    due = [i for i in items if float(i.get("at", 0)) <= now]
    if due:
        save_schedule(db, [i for i in items if i not in due])
    return due


# ------------------------------------------------------------------ "kabari saya" (pantau stok per pengguna)
def _watch_ready(db):
    if getattr(db, "_watch_ok", False):
        return
    with db.lock, db.conn:
        db.conn.execute("CREATE TABLE IF NOT EXISTS watches(user_id INTEGER NOT NULL, chat_id INTEGER NOT NULL, service TEXT NOT NULL, "
                        "country TEXT NOT NULL, created_at REAL NOT NULL, PRIMARY KEY(user_id, service, country))")
    db._watch_ok = True


def watch_add(db, uid, chat_id, service, country, max_per_user=10, now=None) -> str:
    """Tambah pantauan. Hasil: 'ok', 'dup' (sudah ada) atau 'limit' (terlalu banyak)."""
    _watch_ready(db)
    with db.lock, db.conn:
        if db.conn.execute("SELECT 1 FROM watches WHERE user_id=? AND service=? AND country=?", (uid, service, country)).fetchone():
            return "dup"
        if db.conn.execute("SELECT COUNT(*) FROM watches WHERE user_id=?", (uid,)).fetchone()[0] >= max_per_user:
            return "limit"
        db.conn.execute("INSERT INTO watches(user_id,chat_id,service,country,created_at) VALUES(?,?,?,?,?)",
                        (uid, chat_id, service, country, now or time.time()))
    return "ok"


def watch_remove(db, uid, service=None, country=None) -> int:
    """Hapus satu pantauan (service+country) atau semuanya bila keduanya None."""
    _watch_ready(db)
    with db.lock, db.conn:
        if service is None:
            cur = db.conn.execute("DELETE FROM watches WHERE user_id=?", (uid,))
        else:
            cur = db.conn.execute("DELETE FROM watches WHERE user_id=? AND service=? AND country=?", (uid, service, country))
        return cur.rowcount


def watch_has(db, uid, service, country) -> bool:
    _watch_ready(db)
    with db.lock:
        return db.conn.execute("SELECT 1 FROM watches WHERE user_id=? AND service=? AND country=?", (uid, service, country)).fetchone() is not None


def watch_list(db, uid) -> list:
    _watch_ready(db)
    with db.lock:
        return [(r[0], r[1]) for r in db.conn.execute(
            "SELECT service, country FROM watches WHERE user_id=? ORDER BY created_at", (uid,))]


def watch_combos(db) -> list:
    _watch_ready(db)
    with db.lock:
        return [(r[0], r[1]) for r in db.conn.execute("SELECT DISTINCT service, country FROM watches")]


def watch_take(db, service, country) -> list:
    """Ambil semua pemantau kombinasi ini [(user_id, chat_id)] dan hapus dari daftar (pemberitahuan sekali saja)."""
    _watch_ready(db)
    with db.lock, db.conn:
        rows = [(r[0], r[1]) for r in db.conn.execute("SELECT user_id, chat_id FROM watches WHERE service=? AND country=?", (service, country))]
        db.conn.execute("DELETE FROM watches WHERE service=? AND country=?", (service, country))
    return rows


def watch_expire(db, older_than: float) -> int:
    _watch_ready(db)
    with db.lock, db.conn:
        return db.conn.execute("DELETE FROM watches WHERE created_at<?", (older_than,)).rowcount


# ------------------------------------------------------------------ riwayat OTP pengguna
def otp_history(db, uid, limit=10, offset=0, since=0.0) -> list:
    """OTP yang pernah masuk ke pengguna ini, terbaru dulu: [{number, otp, at, service, country}]."""
    with db.lock:
        rows = db.conn.execute(
            """SELECT n.number, n.otp, n.otp_at, s.service, s.country FROM numbers n JOIN sessions s ON s.id=n.session_id
               WHERE s.user_id=? AND n.otp IS NOT NULL AND n.otp<>'' AND COALESCE(n.otp_at, s.created_at)>=?
               ORDER BY COALESCE(n.otp_at, s.created_at) DESC, n.id DESC LIMIT ? OFFSET ?""",
            (uid, since, int(limit), int(offset))).fetchall()
    return [{"number": r[0], "otp": r[1], "at": r[2] or 0, "service": r[3], "country": r[4]} for r in rows]


def otp_history_count(db, uid, since=0.0) -> int:
    with db.lock:
        return db.conn.execute(
            """SELECT COUNT(*) FROM numbers n JOIN sessions s ON s.id=n.session_id
               WHERE s.user_id=? AND n.otp IS NOT NULL AND n.otp<>'' AND COALESCE(n.otp_at, s.created_at)>=?""",
            (uid, since)).fetchone()[0]


# ------------------------------------------------------------------ tombol cepat "pakai lagi"
def recent_combos(db, uid, limit=9) -> list:
    """Layanan+negara yang terakhir dipakai pengguna lewat Get Number (bukan Get File), terbaru dulu: [(service, country)]."""
    with db.lock:
        return [(r[0], r[1]) for r in db.conn.execute(
            """SELECT service, country FROM sessions WHERE user_id=? AND kind='live'
               GROUP BY service, country ORDER BY MAX(created_at) DESC LIMIT ?""", (uid, int(limit)))]


# ------------------------------------------------------------------ rilis fitur: pengguna otomatis dapat menu baru
def _release_ready(db):
    if getattr(db, "_release_ok", False):
        return
    with db.lock, db.conn:
        db.conn.execute("CREATE TABLE IF NOT EXISTS user_release(user_id INTEGER PRIMARY KEY, ver INTEGER NOT NULL)")
    db._release_ok = True


def release_seen(db, uid) -> int:
    """Nomor rilis terakhir yang sudah diterima pengguna ini (0 = belum pernah)."""
    _release_ready(db)
    with db.lock:
        r = db.conn.execute("SELECT ver FROM user_release WHERE user_id=?", (uid,)).fetchone()
    return int(r[0]) if r else 0


def release_mark(db, uid, ver):
    _release_ready(db)
    with db.lock, db.conn:
        db.conn.execute("INSERT INTO user_release(user_id, ver) VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET ver=MAX(ver, excluded.ver)",
                        (uid, int(ver)))


def release_count_pending(db, ver) -> int:
    """Berapa pengguna aktif (tercatat di tabel users, tidak diblokir) yang belum menerima rilis ini."""
    _release_ready(db)
    with db.lock:
        return db.conn.execute(
            "SELECT COUNT(*) FROM users u LEFT JOIN user_release r ON r.user_id=u.user_id "
            "WHERE u.blocked=0 AND COALESCE(r.ver,0)<?", (int(ver),)).fetchone()[0]


# ------------------------------------------------------------------ saldo bayaran per OTP (angka disimpan dalam mikro-dolar: $0.0009 = 900)
def _earn_ready(db):
    if getattr(db, "_earn_ok", False):
        return
    with db.lock, db.conn:
        db.conn.executescript(
            """CREATE TABLE IF NOT EXISTS rates(service TEXT NOT NULL, country TEXT NOT NULL, micro INTEGER NOT NULL,
                                               PRIMARY KEY(service, country));
               CREATE TABLE IF NOT EXISTS earnings(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
                                                  number_id INTEGER NOT NULL UNIQUE, service TEXT NOT NULL, country TEXT NOT NULL,
                                                  micro INTEGER NOT NULL, created_at REAL NOT NULL);
               CREATE INDEX IF NOT EXISTS idx_earn_user ON earnings(user_id, created_at);""")
    db._earn_ok = True


def parse_usd(text, max_usd=5):
    """'0.0009', '0,0009' atau '$0.0009' -> mikro-dolar (int). None bila bukan angka, nol/negatif, atau di atas batas (salah ketik)."""
    try:
        v = Decimal(str(text).strip().lstrip("$").replace(",", "."))
    except (InvalidOperation, ValueError):
        return None
    micro = int((v * 1_000_000).to_integral_value())
    return micro if 0 < micro <= int(max_usd * 1_000_000) else None


def fmt_usd(micro) -> str:
    whole, frac = divmod(int(micro), 1_000_000)
    return f"${whole}." + f"{frac:06d}".rstrip("0").ljust(4, "0")


def rate_set(db, service, country, micro):
    _earn_ready(db)
    with db.lock, db.conn:
        db.conn.execute("INSERT INTO rates(service,country,micro) VALUES(?,?,?) ON CONFLICT(service,country) DO UPDATE SET micro=excluded.micro",
                        (service, country, int(micro)))


def rate_del(db, service, country) -> bool:
    _earn_ready(db)
    with db.lock, db.conn:
        return db.conn.execute("DELETE FROM rates WHERE service=? AND country=?", (service, country)).rowcount > 0


def rate_list(db) -> list:
    _earn_ready(db)
    with db.lock:
        return [(r[0], r[1], r[2]) for r in db.conn.execute("SELECT service, country, micro FROM rates ORDER BY service='*', service, country='*', country")]


def rate_lookup(db, service, country) -> int:
    """Tarif paling spesifik: (layanan, negara) -> (layanan, *) -> (*, *). 0 = tidak ada tarif, OTP tidak dibayar."""
    _earn_ready(db)
    with db.lock:
        for sv, cc in ((service, country), (service, "*"), ("*", "*")):
            r = db.conn.execute("SELECT micro FROM rates WHERE service=? AND country=?", (sv, cc)).fetchone()
            if r:
                return int(r[0])
    return 0


def earn_credit(db, uid, number_id, service, country, micro, now=None, daily_max=0, tz=None) -> int:
    """Catat bayaran satu OTP. Tiap nomor hanya dibayar sekali (kode ulang tidak dihitung). Mengembalikan mikro-dolar yang dicatat, atau 0
    (sudah pernah dibayar / batas harian tercapai)."""
    _earn_ready(db)
    now = now or time.time()
    with db.lock, db.conn:
        if daily_max > 0:
            t0 = day_start(now, tz)
            n = db.conn.execute("SELECT COUNT(*) FROM earnings WHERE user_id=? AND created_at>=? AND created_at<?", (uid, t0, t0 + 86400)).fetchone()[0]
            if n >= daily_max:
                return 0
        cur = db.conn.execute("INSERT OR IGNORE INTO earnings(user_id,number_id,service,country,micro,created_at) VALUES(?,?,?,?,?,?)",
                              (uid, number_id, service, country, int(micro), now))
        return int(micro) if cur.rowcount else 0


def earn_summary(db, uid, now=None, tz=None) -> dict:
    _earn_ready(db)
    t0 = day_start(now, tz)
    with db.lock:
        tot, n = db.conn.execute("SELECT COALESCE(SUM(micro),0), COUNT(*) FROM earnings WHERE user_id=?", (uid,)).fetchone()
        td, nd = db.conn.execute("SELECT COALESCE(SUM(micro),0), COUNT(*) FROM earnings WHERE user_id=? AND created_at>=? AND created_at<?",
                             (uid, t0, t0 + 86400)).fetchone()
    return {"total": int(tot), "count": n, "today": int(td), "count_today": nd}


def earn_recent(db, uid, limit=8) -> list:
    _earn_ready(db)
    with db.lock:
        return [{"service": r[0], "country": r[1], "micro": r[2], "at": r[3]} for r in db.conn.execute(
            "SELECT service, country, micro, created_at FROM earnings WHERE user_id=? ORDER BY id DESC LIMIT ?", (uid, int(limit)))]


def earn_top(db, limit=10) -> list:
    _earn_ready(db)
    with db.lock:
        return [(r[0], r[1], r[2]) for r in db.conn.execute(
            "SELECT user_id, SUM(micro), COUNT(*) FROM earnings GROUP BY user_id ORDER BY SUM(micro) DESC LIMIT ?", (int(limit),))]


def earn_totals(db) -> dict:
    _earn_ready(db)
    with db.lock:
        s, n, u = db.conn.execute("SELECT COALESCE(SUM(micro),0), COUNT(*), COUNT(DISTINCT user_id) FROM earnings").fetchone()
    return {"total": int(s), "count": n, "users": u}


# ------------------------------------------------------------------ mode perawatan: pengguna yang mencoba saat perawatan dikabari setelah selesai
def _maint_ready(db):
    if getattr(db, "_maint_ok", False):
        return
    with db.lock, db.conn:
        db.conn.execute("CREATE TABLE IF NOT EXISTS maint_waiters(user_id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL, ts REAL NOT NULL)")
    db._maint_ok = True


def maint_wait_add(db, uid, chat_id, now=None):
    _maint_ready(db)
    with db.lock, db.conn:
        db.conn.execute("INSERT INTO maint_waiters(user_id,chat_id,ts) VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET ts=excluded.ts, chat_id=excluded.chat_id",
                        (uid, chat_id, now or time.time()))


def maint_wait_take(db, max_age=86400.0) -> list:
    """Ambil (dan kosongkan) daftar pengguna yang mencoba saat perawatan: [(user_id, chat_id)], hanya yang masih baru."""
    _maint_ready(db)
    with db.lock, db.conn:
        rows = [(r[0], r[1]) for r in db.conn.execute("SELECT user_id, chat_id FROM maint_waiters WHERE ts>=?", (time.time() - max_age,))]
        db.conn.execute("DELETE FROM maint_waiters")
    return rows


def maint_wait_count(db) -> int:
    _maint_ready(db)
    with db.lock:
        return db.conn.execute("SELECT COUNT(*) FROM maint_waiters").fetchone()[0]


def parse_duration(tok):
    """'30m', '45mnt', '2j', '2h' -> detik (maksimal 72 jam). None bila bukan durasi."""
    m = re.fullmatch(r"(\d{1,3})\s*(m|mnt|menit|j|jam|h)", (tok or "").strip().lower())
    if not m:
        return None
    n = int(m.group(1)) * (60 if m.group(2) in ("m", "mnt", "menit") else 3600)
    return n if 0 < n <= 72 * 3600 else None


# ---------------------------------------------------------------- pengingat nomor hampir habis
def _remind_ready(db):
    if getattr(db, "_remind_ok", False):
        return
    with db.lock, db.conn:
        db.conn.execute("CREATE TABLE IF NOT EXISTS expiry_reminded(session_id INTEGER PRIMARY KEY, at REAL NOT NULL)")
    db._remind_ok = True


def remind_due(db, now, lead_seconds, min_left_seconds=45):
    """Sesi live aktif yang sebentar lagi habis, belum diingatkan, dan masih punya nomor tanpa OTP.
    Hasil: list (session_id, user_id, chat_id, service, country, sisa_detik, jumlah_nomor_tanpa_otp)."""
    _remind_ready(db)
    out = []
    with db.lock:
        rows = db.conn.execute(
            "SELECT s.id, s.user_id, s.chat_id, s.service, s.country, s.expires_at FROM sessions s "
            "WHERE s.status='active' AND s.kind='live' AND s.expires_at>? AND s.expires_at<=? "
            "AND NOT EXISTS (SELECT 1 FROM expiry_reminded r WHERE r.session_id=s.id)",
            (now + min_left_seconds, now + lead_seconds)).fetchall()
        for r in rows:
            n = db.conn.execute("SELECT COUNT(*) FROM numbers WHERE session_id=? AND active=1 AND (otp IS NULL OR otp='')", (r[0],)).fetchone()[0]
            if n > 0:
                out.append((r[0], r[1], r[2], r[3], r[4], r[5] - now, n))
    return out


def remind_mark(db, session_id, now=None):
    _remind_ready(db)
    with db.lock, db.conn:
        db.conn.execute("INSERT OR REPLACE INTO expiry_reminded(session_id, at) VALUES(?,?)", (session_id, now or time.time()))


def remind_prune(db, older_than):
    _remind_ready(db)
    with db.lock, db.conn:
        db.conn.execute("DELETE FROM expiry_reminded WHERE at<?", (older_than,))


# ---------------------------------------------------------------- pengguna yang kena gangguan provider
def _outage_ready(db):
    if getattr(db, "_outage_ok", False):
        return
    with db.lock, db.conn:
        db.conn.execute("CREATE TABLE IF NOT EXISTS outage_waiters(user_id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL, ts REAL NOT NULL)")
    db._outage_ok = True


def outage_add(db, uid, chat_id, now=None):
    _outage_ready(db)
    with db.lock, db.conn:
        db.conn.execute("INSERT INTO outage_waiters(user_id,chat_id,ts) VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET ts=excluded.ts, chat_id=excluded.chat_id",
                        (uid, chat_id, now or time.time()))


def outage_take(db, max_age=21600.0, now=None) -> list:
    """Ambil (dan kosongkan) pengguna yang terkena gangguan: [(user_id, chat_id)], hanya yang <= max_age detik."""
    _outage_ready(db)
    now = now or time.time()
    with db.lock, db.conn:
        rows = [(r[0], r[1]) for r in db.conn.execute("SELECT user_id, chat_id FROM outage_waiters WHERE ts>=?", (now - max_age,))]
        db.conn.execute("DELETE FROM outage_waiters")
    return rows


def outage_count(db) -> int:
    _outage_ready(db)
    with db.lock:
        return db.conn.execute("SELECT COUNT(*) FROM outage_waiters").fetchone()[0]
