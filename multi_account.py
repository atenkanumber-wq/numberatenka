"""
multi_account.py — Pengelola banyak akun provider OTP (iVAS SMS, Zanex, dll).

Dipakai supaya 1 provider bisa punya beberapa akun:
- Akun dibaca otomatis dari .env: IVAS_API_KEY, IVAS_API_KEY_2, IVAS_API_KEY_3, ...
- Get Number bergiliran antar akun. Kalau satu akun error / saldo habis / stok kosong,
  otomatis pindah ke akun berikutnya, dan akun yang error diistirahatkan sebentar.
- Nomor diingat berasal dari akun mana (tersimpan di file, aman walau bot restart),
  jadi Cek OTP / Change Number / Nomor bermasalah memakai akun yang sama.

Tidak bergantung ke library apa pun (hanya bawaan Python), dan tidak mengubah
cara memanggil API iVAS/Zanex: fungsi API yang sudah ada tinggal dibungkus.

Contoh:
    from multi_account import AccountPool

    IVAS = AccountPool.from_env("ivas", "IVAS_API_KEY")

    # Get Number: fungsi lama get_number(api_key, service, country) dibungkus
    result, akun = IVAS.call_any(get_number, service, country,
                                 ok=lambda r: bool(r))     # hasil kosong -> coba akun lain
    for nomor in result:
        IVAS.remember(nomor, akun)

    # Cek OTP: pakai akun yang sama dengan saat nomor diambil
    otp = IVAS.call_for(nomor, check_otp, nomor)

    # versi async (kalau fungsi API-nya async): await IVAS.acall_any(...), await IVAS.acall_for(...)
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

log = logging.getLogger("multi_account")

COOLDOWN_SECONDS = 120          # akun yang error diistirahatkan 2 menit
MAP_TTL_SECONDS = 6 * 3600      # ingatan nomor -> akun disimpan 6 jam
MAX_ACCOUNTS = 10


class NoAccountAvailable(Exception):
    """Semua akun gagal / sedang istirahat."""


@dataclass
class Account:
    provider: str
    index: int                  # 1, 2, 3, ...
    key: str
    cooldown_until: float = 0.0
    fails: int = 0
    last_error: str = ""
    used: int = 0

    @property
    def name(self) -> str:
        return f"{self.provider}#{self.index}"

    @property
    def masked(self) -> str:
        k = self.key
        return f"{k[:7]}…{k[-4:]}" if len(k) > 12 else "***"

    @property
    def available(self) -> bool:
        return time.time() >= self.cooldown_until

    def __repr__(self) -> str:   # supaya key tidak pernah tercetak penuh di log
        return f"<Account {self.name} {self.masked}>"


class AccountPool:
    def __init__(self, provider: str, keys: list, store_path: Optional[str] = None):
        keys = [k.strip() for k in keys if k and k.strip()]
        if not keys:
            raise ValueError(f"Tidak ada API key untuk {provider}. Isi di .env.")
        self.provider = provider
        self.accounts = [Account(provider, i + 1, k) for i, k in enumerate(keys)]
        self._rr = 0
        self._lock = threading.Lock()
        self.store_path = store_path or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), f"accounts_map_{provider}.json")
        self._map: dict = self._load()

    @classmethod
    def from_env(cls, provider: str, prefix: str, store_path: Optional[str] = None) -> "AccountPool":
        """Baca PREFIX, PREFIX_2, PREFIX_3, ... dari environment (.env harus sudah dimuat)."""
        keys = [os.getenv(prefix, "")]
        keys += [os.getenv(f"{prefix}_{i}", "") for i in range(2, MAX_ACCOUNTS + 1)]
        pool = cls(provider, keys, store_path)
        log.info("%s: %d akun aktif %s", provider, len(pool.accounts), pool.accounts)
        return pool

    # ------------------------------------------------------------ pilih akun
    def _order(self) -> list:
        """Urutan akun untuk dicoba: bergiliran, akun yang sedang istirahat di belakang."""
        with self._lock:
            n = len(self.accounts)
            start = self._rr % n
            self._rr += 1
        ordered = self.accounts[start:] + self.accounts[:start]
        return [a for a in ordered if a.available] + [a for a in ordered if not a.available]

    def _fail(self, acc: Account, err) -> None:
        acc.fails += 1
        acc.last_error = str(err)[:200]
        acc.cooldown_until = time.time() + COOLDOWN_SECONDS
        log.warning("%s gagal (%s), istirahat %ds", acc.name, acc.last_error, COOLDOWN_SECONDS)

    def _ok(self, acc: Account) -> None:
        acc.fails = 0
        acc.cooldown_until = 0
        acc.used += 1

    def call_any(self, fn: Callable, *args, ok: Optional[Callable[[Any], bool]] = None, **kwargs):
        """Panggil fn(api_key, *args) ke akun bergiliran sampai ada yang berhasil.
        ok(hasil) -> False berarti hasil dianggap gagal (mis. stok kosong) lalu coba akun lain.
        Return (hasil, akun)."""
        errors = []
        for acc in self._order():
            try:
                res = fn(acc.key, *args, **kwargs)
            except Exception as e:
                self._fail(acc, e); errors.append(f"{acc.name}: {e}"); continue
            if ok is not None and not ok(res):
                errors.append(f"{acc.name}: hasil kosong")
                log.info("%s: hasil kosong, coba akun lain", acc.name)
                continue
            self._ok(acc)
            log.info("%s dipakai", acc.name)
            return res, acc
        raise NoAccountAvailable(f"Semua akun {self.provider} gagal: " + " | ".join(errors))

    async def acall_any(self, fn: Callable, *args, ok: Optional[Callable[[Any], bool]] = None, **kwargs):
        """Sama seperti call_any, untuk fungsi API async (atau sync, dijalankan di thread)."""
        errors = []
        for acc in self._order():
            try:
                res = fn(acc.key, *args, **kwargs) if asyncio.iscoroutinefunction(fn) \
                    else await asyncio.to_thread(fn, acc.key, *args, **kwargs)
                if asyncio.iscoroutine(res):
                    res = await res
            except Exception as e:
                self._fail(acc, e); errors.append(f"{acc.name}: {e}"); continue
            if ok is not None and not ok(res):
                errors.append(f"{acc.name}: hasil kosong"); continue
            self._ok(acc)
            log.info("%s dipakai", acc.name)
            return res, acc
        raise NoAccountAvailable(f"Semua akun {self.provider} gagal: " + " | ".join(errors))

    # ------------------------------------------------------------ nomor -> akun
    @staticmethod
    def _norm(number) -> str:
        return "".join(ch for ch in str(number) if ch.isdigit())

    def remember(self, number, acc: Account) -> None:
        self._map[self._norm(number)] = {"acc": acc.index, "t": time.time()}
        self._save()

    def remember_many(self, numbers, acc: Account) -> None:
        now = time.time()
        for n in numbers:
            self._map[self._norm(n)] = {"acc": acc.index, "t": now}
        self._save()

    def forget(self, number) -> None:
        if self._map.pop(self._norm(number), None) is not None:
            self._save()

    def account_for(self, number) -> Account:
        """Akun asal nomor. Kalau tidak tercatat (mis. nomor lama), pakai akun 1."""
        item = self._map.get(self._norm(number))
        if item:
            for a in self.accounts:
                if a.index == item["acc"]:
                    return a
        return self.accounts[0]

    def call_for(self, number, fn: Callable, *args, **kwargs):
        """Panggil fn(api_key, *args) memakai akun asal nomor."""
        return fn(self.account_for(number).key, *args, **kwargs)

    async def acall_for(self, number, fn: Callable, *args, **kwargs):
        key = self.account_for(number).key
        if asyncio.iscoroutinefunction(fn):
            return await fn(key, *args, **kwargs)
        return await asyncio.to_thread(fn, key, *args, **kwargs)

    # ------------------------------------------------------------ status (untuk owner)
    def status_text(self) -> str:
        lines = [f"<b>{self.provider.upper()}</b> — {len(self.accounts)} akun"]
        for a in self.accounts:
            st = "✅ aktif" if a.available else f"⏸ istirahat {int(a.cooldown_until - time.time())}s"
            extra = f" — error: {a.last_error}" if a.last_error and not a.available else ""
            lines.append(f"Akun {a.index} ({a.masked}): {st}, dipakai {a.used}x{extra}")
        return "\n".join(lines)

    # ------------------------------------------------------------ simpan
    def _load(self) -> dict:
        try:
            with open(self.store_path, encoding="utf-8") as f:
                data = json.load(f)
            now = time.time()
            return {k: v for k, v in data.items() if now - v.get("t", 0) < MAP_TTL_SECONDS}
        except Exception:
            return {}

    def _save(self) -> None:
        now = time.time()
        with self._lock:
            self._map = {k: v for k, v in self._map.items() if now - v.get("t", 0) < MAP_TTL_SECONDS}
            tmp = self.store_path + ".tmp"
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self._map, f)
                os.replace(tmp, self.store_path)
            except OSError as e:
                log.warning("gagal simpan peta akun: %s", e)
