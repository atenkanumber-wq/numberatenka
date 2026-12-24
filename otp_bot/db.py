"""Penyimpanan SQLite: sesi, nomor, dan OTP."""
import sqlite3
import threading
import time


class DB:
    def __init__(self, path: str):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        self.bad_ttl = 48 * 3600   # detik nomor yang dilaporkan dihindari (diatur bot dari BAD_NUMBER_HOURS)
        with self.lock, self.conn:
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sessions(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    chat_id INTEGER NOT NULL,
                    message_id INTEGER,
                    service TEXT NOT NULL,
                    country TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',   -- active | closed | expired
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS numbers(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id INTEGER NOT NULL REFERENCES sessions(id),
                    number TEXT NOT NULL,
                    ref TEXT NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1,
                    otp TEXT,
                    otp_at REAL
                );
                CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
                CREATE TABLE IF NOT EXISTS users(
                    user_id INTEGER PRIMARY KEY,
                    chat_id INTEGER NOT NULL,
                    first_seen REAL NOT NULL,
                    last_seen REAL NOT NULL,
                    blocked INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS bad_numbers(
                    digits TEXT PRIMARY KEY,
                    reported_at REAL NOT NULL,
                    user_id INTEGER,
                    service TEXT,
                    country TEXT,
                    reports INTEGER NOT NULL DEFAULT 1
                );
                CREATE INDEX IF NOT EXISTS idx_sessions_status ON sessions(status);
                CREATE INDEX IF NOT EXISTS idx_numbers_session ON numbers(session_id);
                """
            )
        with self.lock, self.conn:  # migrasi untuk bot.db lama: kolom jenis sesi (live | file)
            cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(sessions)")}
            if "kind" not in cols:
                self.conn.execute("ALTER TABLE sessions ADD COLUMN kind TEXT NOT NULL DEFAULT 'live'")
            ncols = {r["name"] for r in self.conn.execute("PRAGMA table_info(numbers)")}
            if "otp_sig" not in ncols:  # tanda pengenal SMS OTP terakhir (deteksi kirim ulang kode yang sama)
                self.conn.execute("ALTER TABLE numbers ADD COLUMN otp_sig TEXT")
            if "otp_count" not in ncols:  # berapa kali nomor ini menerima OTP (kode ke-N)
                self.conn.execute("ALTER TABLE numbers ADD COLUMN otp_count INTEGER NOT NULL DEFAULT 0")
            if "closed_at" not in cols:  # waktu sesi ditutup (untuk masa pendinginan nomor)
                self.conn.execute("ALTER TABLE sessions ADD COLUMN closed_at REAL")

        with self.lock, self.conn:  # pengguna lama (sebelum tabel users ada) dikenali dari riwayat sesi
            self.conn.execute(
                """INSERT OR IGNORE INTO users(user_id,chat_id,first_seen,last_seen)
                   SELECT user_id, chat_id, MIN(created_at), MAX(created_at) FROM sessions
                   WHERE user_id=chat_id GROUP BY user_id, chat_id"""
            )

    # ---------- pengguna (untuk siaran) ----------
    def touch_user(self, user_id, chat_id):
        now = time.time()
        with self.lock, self.conn:
            self.conn.execute(
                """INSERT INTO users(user_id,chat_id,first_seen,last_seen) VALUES(?,?,?,?)
                   ON CONFLICT(user_id) DO UPDATE SET chat_id=excluded.chat_id, last_seen=excluded.last_seen, blocked=0""",
                (user_id, chat_id, now, now),
            )

    def broadcast_users(self):
        with self.lock:
            return [r["chat_id"] for r in self.conn.execute("SELECT chat_id FROM users WHERE blocked=0 ORDER BY user_id")]

    def mark_blocked(self, chat_id):
        with self.lock, self.conn:
            self.conn.execute("UPDATE users SET blocked=1 WHERE chat_id=?", (chat_id,))

    # ---------- sesi ----------
    def create_session(self, user_id, chat_id, service, country, minutes, kind="live") -> int:
        now = time.time()
        with self.lock, self.conn:
            cur = self.conn.execute(
                "INSERT INTO sessions(user_id,chat_id,service,country,created_at,expires_at,kind) VALUES(?,?,?,?,?,?,?)",
                (user_id, chat_id, service, country, now, now + minutes * 60, kind),
            )
            return cur.lastrowid

    def set_message(self, session_id, message_id):
        with self.lock, self.conn:
            self.conn.execute("UPDATE sessions SET message_id=? WHERE id=?", (message_id, session_id))

    def get_session(self, session_id):
        with self.lock:
            return self.conn.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()

    def active_session_of(self, user_id):
        with self.lock:
            return self.conn.execute(
                "SELECT * FROM sessions WHERE user_id=? AND status='active' AND kind='live' ORDER BY id DESC LIMIT 1",
                (user_id,),
            ).fetchone()

    def active_sessions_of(self, user_id):
        """Semua sesi aktif user (live + file)."""
        with self.lock:
            return self.conn.execute(
                "SELECT * FROM sessions WHERE user_id=? AND status='active' ORDER BY id", (user_id,)
            ).fetchall()

    def active_sessions(self):
        with self.lock:
            return self.conn.execute("SELECT * FROM sessions WHERE status='active'").fetchall()

    def close_session(self, session_id, status="closed"):
        with self.lock, self.conn:
            self.conn.execute("UPDATE sessions SET status=?, closed_at=? WHERE id=?", (status, time.time(), session_id))
            self.conn.execute("UPDATE numbers SET active=0 WHERE session_id=?", (session_id,))

    # ---------- nomor ----------
    def add_numbers(self, session_id, items):
        with self.lock, self.conn:
            self.conn.executemany(
                "INSERT INTO numbers(session_id,number,ref) VALUES(?,?,?)",
                [(session_id, n, r) for n, r in items],
            )

    def deactivate_numbers(self, session_id):
        with self.lock, self.conn:
            self.conn.execute("UPDATE numbers SET active=0 WHERE session_id=?", (session_id,))

    def deactivate_number(self, session_id, number_id) -> bool:
        """Keluarkan SATU nomor dari sesi (nomor lain tetap). True kalau memang ada yang berubah."""
        with self.lock, self.conn:
            cur = self.conn.execute(
                "UPDATE numbers SET active=0 WHERE id=? AND session_id=? AND active=1", (number_id, session_id)
            )
            return cur.rowcount > 0

    def active_numbers(self, session_id):
        with self.lock:
            return self.conn.execute(
                "SELECT * FROM numbers WHERE session_id=? AND active=1 ORDER BY id", (session_id,)
            ).fetchall()

    def busy_numbers(self, cooldown: float) -> set[str]:
        """Nomor (hanya digit) yang sedang dipakai sesi aktif atau baru ditutup dalam `cooldown` detik."""
        with self.lock:
            rows = self.conn.execute(
                """SELECT n.number FROM numbers n JOIN sessions s ON s.id=n.session_id
                   WHERE s.status='active' OR (s.closed_at IS NOT NULL AND s.closed_at>=?)""",
                (time.time() - cooldown,),
            ).fetchall()
            bad = self.conn.execute("SELECT digits FROM bad_numbers WHERE reported_at>=?", (time.time() - self.bad_ttl,)).fetchall()
        return {"".join(c for c in r["number"] if c.isdigit()) for r in rows} | {r["digits"] for r in bad}

    def report_bad(self, numbers, user_id, service, country) -> int:
        """Catat nomor bermasalah (hanya digit). Dilaporkan lagi = hitungan naik & waktu diperbarui."""
        now, n = time.time(), 0
        with self.lock, self.conn:
            for num in numbers:
                d = "".join(c for c in num if c.isdigit())
                if not d:
                    continue
                self.conn.execute(
                    """INSERT INTO bad_numbers(digits,reported_at,user_id,service,country) VALUES(?,?,?,?,?)
                       ON CONFLICT(digits) DO UPDATE SET reported_at=excluded.reported_at, reports=reports+1,
                       user_id=excluded.user_id""",
                    (d, now, user_id, service, country),
                )
                n += 1
        return n

    def bad_count(self, since) -> int:
        with self.lock:
            return self.conn.execute("SELECT COUNT(*) FROM bad_numbers WHERE reported_at>=?", (since,)).fetchone()[0]

    def set_otp(self, number_id, otp, sig=None):
        with self.lock, self.conn:
            self.conn.execute("UPDATE numbers SET otp=?, otp_at=?, otp_sig=?, otp_count=otp_count+1 WHERE id=?", (str(otp), time.time(), sig, number_id))

    def numbers_of_user(self, user_id, since):
        with self.lock:
            return self.conn.execute(
                """SELECT n.*, s.service, s.country FROM numbers n JOIN sessions s ON s.id=n.session_id
                   WHERE s.user_id=? AND s.created_at>=? ORDER BY n.id""",
                (user_id, since),
            ).fetchall()

    def traffic_since(self, since, until=None):
        """Jumlah OTP masuk per negara pada [since, until) (until kosong = sampai sekarang)."""
        with self.lock:
            return self.conn.execute(
                """SELECT s.country AS country, COUNT(*) AS n FROM numbers n
                   JOIN sessions s ON s.id=n.session_id
                   WHERE n.otp IS NOT NULL AND n.otp_at>=? AND n.otp_at<? GROUP BY s.country""",
                (since, until if until is not None else 1e18),
            ).fetchall()

    def diag_counts(self):
        """(sesi live aktif, sesi file aktif, nomor aktif yang belum dapat OTP, OTP 1 jam, OTP 24 jam)."""
        now = time.time()
        with self.lock:
            q = lambda sql, *a: self.conn.execute(sql, a).fetchone()[0]
            return (
                q("SELECT COUNT(*) FROM sessions WHERE status='active' AND kind='live'"),
                q("SELECT COUNT(*) FROM sessions WHERE status='active' AND kind='file'"),
                q("SELECT COUNT(*) FROM numbers n JOIN sessions s ON s.id=n.session_id WHERE s.status='active' AND n.active=1 AND n.otp IS NULL"),
                q("SELECT COUNT(*) FROM numbers WHERE otp_at>=?", now - 3600),
                q("SELECT COUNT(*) FROM numbers WHERE otp_at>=?", now - 86400),
            )

    def session_outcome(self, service, country, since):
        """(jumlah sesi Get Number selesai, berapa yang menerima ≥1 OTP) untuk service+negara sejak `since`."""
        with self.lock:
            r = self.conn.execute(
                """SELECT COUNT(*) AS total,
                          COALESCE(SUM(EXISTS(SELECT 1 FROM numbers n WHERE n.session_id=s.id AND n.otp IS NOT NULL)), 0) AS ok
                   FROM sessions s WHERE s.kind='live' AND s.status!='active' AND s.service=? AND s.country=? AND s.created_at>=?""",
                (service, country, since),
            ).fetchone()
        return r["total"], r["ok"]

    def ended_live_combos(self, since):
        with self.lock:
            return [(r["service"], r["country"]) for r in self.conn.execute(
                "SELECT DISTINCT service, country FROM sessions WHERE kind='live' AND status!='active' AND created_at>=?", (since,))]

    def get_meta(self, key, default=None):
        with self.lock:
            r = self.conn.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
            return r["v"] if r else default

    def set_meta(self, key, value):
        with self.lock, self.conn:
            self.conn.execute("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (key, str(value)))

    def recent_traffic(self, limit=10):
        with self.lock:
            return self.conn.execute(
                """SELECT n.number, n.otp_at, s.service, s.country FROM numbers n
                   JOIN sessions s ON s.id=n.session_id
                   WHERE n.otp IS NOT NULL ORDER BY n.otp_at DESC LIMIT ?""",
                (limit,),
            ).fetchall()
