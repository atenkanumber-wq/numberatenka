"""
referral.py — program referral + leaderboard OTP untuk bot.

Memakai file SQLite sendiri (referral.db, satu folder dengan database bot) sehingga tidak menyentuh db.py / database utama.
  users : siapa saja yang pernah memakai bot (nama untuk leaderboard) + siapa yang mengajaknya (referrer)
  otps  : satu baris per NOMOR yang menerima OTP (kode ulang di nomor yang sama tidak dihitung dua kali)

Aturan referral (anti curang):
  - hanya pengguna BARU yang dihitung (pengguna yang sudah ada sebelum fitur ini dipasang tidak bisa di-referralkan)
  - pengguna baru hanya bisa dihitung sekali, dan hanya bila /start lewat link dilakukan pada kontak pertamanya (maks 2 menit)
  - mengajak diri sendiri ditolak
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time

log = logging.getLogger("referral")

FRESH_SECONDS = 120     # pengguna dianggap "baru" bila kontak pertamanya < 2 menit lalu


class Referral:
    def __init__(self, path: str):
        self.path = path
        self._lock = threading.Lock()
        self.c = sqlite3.connect(path, check_same_thread=False, timeout=15)
        self.c.row_factory = sqlite3.Row
        with self._lock:
            try:
                self.c.execute("PRAGMA journal_mode=WAL")
            except sqlite3.DatabaseError:
                pass
            self.c.executescript(
                """
                CREATE TABLE IF NOT EXISTS users(
                    uid INTEGER PRIMARY KEY, name TEXT, username TEXT,
                    first_seen REAL, referrer INTEGER, ref_at REAL);
                CREATE INDEX IF NOT EXISTS ix_users_ref ON users(referrer);
                CREATE TABLE IF NOT EXISTS otps(
                    num_id INTEGER, uid INTEGER, ts REAL, service TEXT,
                    UNIQUE(num_id, uid));
                CREATE INDEX IF NOT EXISTS ix_otps_ts ON otps(ts);
                CREATE INDEX IF NOT EXISTS ix_otps_uid ON otps(uid);
                """
            )
            self.c.commit()

    # ------------------------------------------------------------ pengguna
    def seed_existing(self, uids) -> int:
        """Pengguna lama (sudah ada sebelum fitur ini) ditandai first_seen=0: tidak bisa dihitung sebagai referral."""
        n = 0
        with self._lock:
            for u in uids:
                try:
                    cur = self.c.execute("INSERT OR IGNORE INTO users(uid, first_seen) VALUES(?, 0)", (int(u),))
                    n += cur.rowcount
                except (TypeError, ValueError):
                    continue
            self.c.commit()
        return n

    def note_user(self, uid: int, first_name: str = "", last_name: str = "", username: str = "") -> bool:
        """Catat / perbarui nama. True bila pengguna ini baru pertama kali tercatat."""
        name = " ".join(x for x in (first_name or "", last_name or "") if x).strip()
        now = time.time()
        with self._lock:
            row = self.c.execute("SELECT uid FROM users WHERE uid=?", (uid,)).fetchone()
            if row is None:
                self.c.execute("INSERT INTO users(uid, name, username, first_seen) VALUES(?,?,?,?)",
                               (uid, name, username or "", now))
                self.c.commit()
                return True
            self.c.execute("UPDATE users SET name=?, username=? WHERE uid=?", (name, username or "", uid))
            self.c.commit()
            return False

    def bind(self, uid: int, referrer: int) -> str:
        """Hubungkan pengguna baru ke pengajaknya. Return: ok / self / unknown / old / already."""
        if uid == referrer:
            return "self"
        now = time.time()
        with self._lock:
            ref = self.c.execute("SELECT uid FROM users WHERE uid=?", (referrer,)).fetchone()
            if ref is None:
                return "unknown"
            me = self.c.execute("SELECT first_seen, referrer FROM users WHERE uid=?", (uid,)).fetchone()
            if me is None:
                return "unknown"
            if me["referrer"]:
                return "already"
            if not me["first_seen"] or now - me["first_seen"] > FRESH_SECONDS:
                return "old"
            self.c.execute("UPDATE users SET referrer=?, ref_at=? WHERE uid=?", (referrer, now, uid))
            self.c.commit()
            return "ok"

    def referral_stats(self, uid: int) -> tuple[int, int]:
        """(jumlah orang yang diajak, di antaranya yang sudah pernah dapat OTP)."""
        with self._lock:
            total = self.c.execute("SELECT COUNT(*) FROM users WHERE referrer=?", (uid,)).fetchone()[0]
            active = self.c.execute(
                "SELECT COUNT(*) FROM users u WHERE u.referrer=? AND EXISTS(SELECT 1 FROM otps o WHERE o.uid=u.uid)",
                (uid,)).fetchone()[0]
        return total, active

    def name_of(self, uid: int) -> str:
        with self._lock:
            r = self.c.execute("SELECT name, username FROM users WHERE uid=?", (uid,)).fetchone()
        if r and (r["name"] or "").strip():
            return r["name"].strip()
        if r and r["username"]:
            return "@" + r["username"]
        return f"User {str(uid)[-4:]}"

    # ------------------------------------------------------------ OTP & leaderboard
    def add_otp(self, uid: int, num_id: int, service: str = "") -> None:
        with self._lock:
            self.c.execute("INSERT OR IGNORE INTO otps(num_id, uid, ts, service) VALUES(?,?,?,?)",
                           (int(num_id), int(uid), time.time(), service or ""))
            self.c.commit()

    def ranking(self, since: float, exclude=(), until: float | None = None) -> list[tuple[int, int]]:
        """[(uid, jumlah_otp)] terurut: terbanyak dulu; sama banyak → yang lebih dulu mencapainya.
        since/until = batas waktu (epoch); until kosong = sampai sekarang."""
        with self._lock:
            rows = self.c.execute(
                "SELECT uid, COUNT(*) AS c, MAX(ts) AS m FROM otps WHERE ts>=? AND ts<? GROUP BY uid ORDER BY c DESC, m ASC",
                (since, until if until is not None else 4e12)).fetchall()
        ex = set(exclude)
        return [(r["uid"], r["c"]) for r in rows if r["uid"] not in ex]
