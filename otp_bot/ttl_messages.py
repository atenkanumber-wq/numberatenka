"""
ttl_messages.py — jadwal hapus pesan otomatis (mis. file Get File pengguna biasa setelah sesinya habis).

Disimpan di SQLite (ttl_messages.db, satu folder dengan database bot) supaya jadwal tetap jalan walau bot di-restart.
Bot memanggil due() secara berkala lalu menghapus pesannya di Telegram dan memanggil done()/fail().
"""

from __future__ import annotations

import sqlite3
import threading
import time

MAX_ATTEMPTS = 5


class TtlMessages:
    def __init__(self, path: str):
        self._lock = threading.Lock()
        self.c = sqlite3.connect(path, check_same_thread=False, timeout=15)
        with self._lock:
            try:
                self.c.execute("PRAGMA journal_mode=WAL")
            except sqlite3.DatabaseError:
                pass
            self.c.executescript(
                """
                CREATE TABLE IF NOT EXISTS ttl(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER, message_id INTEGER,
                    delete_at REAL, attempts INTEGER DEFAULT 0);
                CREATE INDEX IF NOT EXISTS ix_ttl_at ON ttl(delete_at);
                """
            )
            self.c.commit()

    def add(self, chat_id: int, message_ids, delete_at: float) -> None:
        with self._lock:
            self.c.executemany(
                "INSERT INTO ttl(chat_id, message_id, delete_at) VALUES(?,?,?)",
                [(int(chat_id), int(m), float(delete_at)) for m in message_ids if m],
            )
            self.c.commit()

    def due(self, now: float, limit: int = 50) -> list[tuple[int, int, int]]:
        """[(id, chat_id, message_id)] yang sudah waktunya dihapus."""
        with self._lock:
            rows = self.c.execute(
                "SELECT id, chat_id, message_id FROM ttl WHERE delete_at<=? ORDER BY delete_at LIMIT ?", (now, limit)
            ).fetchall()
        return [(r[0], r[1], r[2]) for r in rows]

    def done(self, rid: int) -> None:
        with self._lock:
            self.c.execute("DELETE FROM ttl WHERE id=?", (rid,))
            self.c.commit()

    def fail(self, rid: int) -> None:
        """Gagal sementara (jaringan / batas laju): coba lagi nanti; setelah MAX_ATTEMPTS kali, menyerah."""
        with self._lock:
            self.c.execute("UPDATE ttl SET attempts=attempts+1, delete_at=? WHERE id=?", (time.time() + 60, rid))
            self.c.execute("DELETE FROM ttl WHERE id=? AND attempts>=?", (rid, MAX_ATTEMPTS))
            self.c.commit()

    def pending(self) -> int:
        with self._lock:
            return self.c.execute("SELECT COUNT(*) FROM ttl").fetchone()[0]
