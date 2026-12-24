"""Provider nomor virtual.

Bot hanya bicara dengan interface `Provider`. Provider tersedia:
  - mock  : data palsu untuk demo/tes
  - zenex : Zenex Network Core API v4 (lihat ZenexProvider)
  - smscash : SMScash (API kompatibel SMS-Activate, lihat smscash.py)

Gunakan hanya layanan/API penyedia nomor yang sah dan sesuai ketentuan
layanan tujuan (misalnya untuk verifikasi akun milik sendiri, QA, atau
bisnis resmi Anda).
"""
import hashlib
import logging
import random
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from dataclasses import dataclass

import requests

import config
from countries import iso_from_english, lookup_dial, name_of_iso

log = logging.getLogger("provider")


@dataclass
class Service:
    code: str
    name: str
    stock: int


@dataclass
class Country:
    code: str      # ISO-2, mis. "MA"
    name: str      # mis. "MAROKO"
    stock: int


@dataclass
class Num:
    number: str    # mis. "+212661414220"
    ref: str       # ID di sisi provider (untuk polling OTP & release)


class ProviderError(Exception):
    pass


class Otp(str):
    """Kode OTP + tanda pengenal pesan SMS-nya (`sig`). Bot membandingkan `sig`, bukan nilai kode, sehingga SMS baru
    dengan kode yang sama (kirim ulang) tetap dianggap OTP baru dan ditampilkan lagi."""

    def __new__(cls, code, sig=""):
        o = super().__new__(cls, code)
        o.sig = str(sig)
        return o


class Stats:
    """Catatan kesehatan satu jalur API (untuk /diag)."""

    def __init__(self):
        self.ok_at = self.err_at = 0.0
        self.err, self.errs, self.total_err = "", 0, 0
        self.newest = 0.0          # waktu SMS terbaru yang terlihat di akun provider
        self.seen = 0              # jumlah SMS yang terlihat pada pengecekan terakhir

    def ok(self):
        self.ok_at, self.errs = time.time(), 0

    def fail(self, e):
        self.err_at, self.err, self.errs, self.total_err = time.time(), str(e), self.errs + 1, self.total_err + 1

    @staticmethod
    def ago(ts: float) -> str:
        if not ts:
            return "belum pernah"
        d = int(time.time() - ts)
        return f"{d} dtk lalu" if d < 120 else (f"{d // 60} mnt lalu" if d < 7200 else f"{d // 3600} jam lalu")

    def line(self, name: str) -> str:
        if not self.ok_at and not self.total_err:
            return f"{name}: belum dipakai sejak bot menyala (tidak ada nomor aktif dari provider ini)"
        out = f"{name}: cek terakhir {'OK ' + self.ago(self.ok_at) if self.ok_at else 'BELUM PERNAH BERHASIL'}"
        if self.errs:
            out += f" • ERROR beruntun {self.errs} (terakhir {self.ago(self.err_at)}): {self.err[:120]}"
        elif self.total_err:
            out += f" • total error {self.total_err}"
        out += f"\n   SMS terbaru di akun: {self.ago(self.newest) if self.newest else '-'} ({self.seen} SMS terlihat)"
        return out


class Provider:
    ref_prefix = ""   # awalan ref nomor milik provider ini ("" = provider bawaan/Zenex); dipakai CompositeProvider

    def services(self) -> list[Service]:
        raise NotImplementedError

    def countries(self, service: str) -> list[Country]:
        raise NotImplementedError

    def acquire(self, service: str, country: str, count: int) -> list[Num]:
        raise NotImplementedError

    def poll(self, refs: list[str]) -> dict[str, str]:
        """Kembalikan {ref: kode_otp} untuk nomor yang OTP-nya sudah masuk."""
        raise NotImplementedError

    def release(self, refs: list[str]) -> None:
        """Lepas/batalkan nomor di provider (opsional)."""

    def sms_text(self, ref: str) -> str:
        """Isi SMS terakhir untuk nomor ini (dipakai menebak bahasa di grup). Kosong bila tak ada."""
        return ""

    def diag(self) -> list[str]:
        """Baris diagnosa untuk perintah admin /diag."""
        return []

    def pool_stock(self) -> dict:
        """Stok NYATA yang dimiliki akun: {(service, iso): (nama_service, jumlah_total)}. Kosong bila provider
        tidak punya stok tetap (mis. Zenex membuat nomor saat diminta). Dipakai pengumuman NEW STOCK ADD."""
        return {}

    def live_feed(self, limit: int = 10) -> list[dict] | None:
        """Feed OTP publik untuk "Live Traffic": [{time, service, country_iso, number}].
        None = tidak didukung (bot memakai data lokal)."""
        return None


# --------------------------------------------------------------------------
# MOCK — data palsu untuk demo & pengujian, tidak mengirim apa pun ke luar.
# --------------------------------------------------------------------------
_MOCK_COUNTRIES = {
    # code: (nama, kode telepon, panjang nomor lokal, stok dasar)
    "MA": ("MAROKO", "212", 9, 11855),
    "ID": ("INDONESIA", "62", 10, 9320),
    "US": ("AMERIKA SERIKAT", "1", 10, 7410),
    "GB": ("INGGRIS", "44", 10, 5230),
    "IN": ("INDIA", "91", 10, 8800),
    "BR": ("BRASIL", "55", 11, 4120),
    "VN": ("VIETNAM", "84", 9, 3650),
    "PH": ("FILIPINA", "63", 10, 2990),
}
_MOCK_SERVICES = {"whatsapp": ("WHATSAPP", 1.0), "telegram": ("TELEGRAM", 0.6), "facebook": ("FACEBOOK", 0.4)}


class MockProvider(Provider):
    def __init__(self):
        self.created: dict[str, float] = {}

    def services(self):
        total = sum(v[3] for v in _MOCK_COUNTRIES.values())
        return [Service(code, name, int(total * f)) for code, (name, f) in _MOCK_SERVICES.items()]

    def countries(self, service):
        f = _MOCK_SERVICES[service][1]
        out = [Country(cc, n, int(stock * f)) for cc, (n, _d, _l, stock) in _MOCK_COUNTRIES.items()]
        return sorted(out, key=lambda c: -c.stock)

    def acquire(self, service, country, count):
        if country not in _MOCK_COUNTRIES:
            raise ProviderError("Negara tidak tersedia")
        _n, dial, length, _s = _MOCK_COUNTRIES[country]
        nums = []
        for _ in range(count):
            local = "".join(random.choice("0123456789") for _ in range(length))
            number = f"+{dial}{local}"
            self.created[number] = time.time()
            nums.append(Num(number, number))
        return nums

    def poll(self, refs):
        out = {}
        now = time.time()
        for ref in refs:
            t0 = self.created.get(ref)
            if t0 is None:
                continue
            h = int(hashlib.sha256(ref.encode()).hexdigest(), 16)
            # ~60% nomor "dapat" OTP, setelah MOCK_OTP_DELAY + jitter 0..MOCK_OTP_DELAY detik
            jitter = (h >> 8) % (int(config.MOCK_OTP_DELAY) + 1)
            if h % 10 < 6 and now - t0 >= config.MOCK_OTP_DELAY + jitter:
                out[ref] = f"{(h >> 16) % 900000 + 100000}"
        return out


# --------------------------------------------------------------------------
# ZENEX — Zenex Network Core API v4.0
#   GET  /v1/active-ranges            → service + range (prefix) yang sedang aktif
#   POST /v1/getnum {"range": ...}    → 1 nomor per panggilan
#   GET  /v1/numsuccess/info          → semua SMS masuk milik akun (multi-OTP, nid *_0, *_1)
#   GET  {web}/api/v1/global-broadcast→ feed OTP publik (nomor disensor)
# Auth: header `mapikey`. Dokumentasi tidak menyediakan endpoint cancel/release.
# --------------------------------------------------------------------------
RANGES_TTL = 120.0  # detik; server sudah cache 60s, saran polling 2–5 menit


def _digits(s) -> str:
    return re.sub(r"\D", "", str(s or ""))


def extract_code(text: str) -> str:
    """Ambil kode dari isi SMS: '123-456' (WhatsApp) → '123456', atau angka 4–8 digit pertama."""
    text = text or ""
    m = re.search(r"(?<!\d)(\d{3})-(\d{3})(?!\d)", text)
    if m:
        return m.group(1) + m.group(2)
    m = re.search(r"(?<![\d+])\d{4,8}(?!\d)", text)
    return m.group(0) if m else text.strip()[:32]


class ZenexProvider(Provider):
    def __init__(self, api_key: str | None = None, prefix: str = "", label: str = "Zenex"):
        api_key = config.ZENEX_API_KEY if api_key is None else api_key
        if not api_key:
            raise ProviderError("ZENEX_API_KEY belum diisi di .env")
        self.prefix, self.label = prefix, label   # prefix: awalan ref untuk akun ke-2 dst (tanpa angka), mis. "zb:"
        self.api = config.ZENEX_API_BASE.rstrip("/")
        self.web = config.ZENEX_WEB_BASE.rstrip("/")
        self.http = requests.Session()
        self.http.headers.update({"mapikey": api_key, "Accept": "application/json"})
        self._ranges: list[dict] = []
        self._ranges_at = 0.0
        self._texts: dict[str, str] = {}  # ref -> isi SMS terakhir
        self.stats = Stats()

    # ---- HTTP ----
    def _request(self, method: str, url: str, **kw) -> dict:
        r = None
        for attempt in range(2):  # gangguan jaringan sesaat: coba sekali lagi sebelum menyerah
            try:
                r = self.http.request(method, url, timeout=20, **kw)
                break
            except requests.RequestException as e:
                if attempt == 1:
                    raise ProviderError(f"Tidak bisa menghubungi Zenex ({type(e).__name__})")
                time.sleep(1.0)
        try:
            data = r.json()
        except ValueError:
            raise ProviderError(f"Respon Zenex tidak valid (HTTP {r.status_code})")
        if not isinstance(data, dict):
            raise ProviderError("Format respon Zenex tidak dikenal")
        meta = data.get("meta") or {}
        if not r.ok or data.get("success") is False or meta.get("code", 200) != 200:
            msg = data.get("message") or data.get("error") or f"HTTP {r.status_code}"
            raise ProviderError(f"Zenex: {msg}")
        return data

    # ---- range aktif → service / negara ----
    def _active_ranges(self) -> list[dict]:
        if self._ranges and time.time() - self._ranges_at < RANGES_TTL:
            return self._ranges
        try:
            data = self._request("GET", f"{self.api}/v1/active-ranges")
        except ProviderError:
            if self._ranges:  # pakai cache lama bila Zenex sedang error
                log.warning("active-ranges gagal, memakai cache lama")
                return self._ranges
            raise
        out = []
        for it in (data.get("data") or {}).get("active_ranges") or []:
            rng, svc = str(it.get("range", "")).strip(), str(it.get("service", "")).strip()
            prefix = _digits(rng.upper().split("X")[0])
            if not rng or not svc or not prefix:
                continue
            iso, cname = lookup_dial(prefix)
            out.append(
                {
                    "range": rng,
                    "service": re.sub(r"[^a-z0-9]", "", svc.lower()),
                    "service_name": svc.upper(),
                    "iso": iso,
                    "country": cname,
                    "hits": int(it.get("hits") or 0),
                }
            )
        # range manual (EXTRA_RANGES): ditampilkan walau tidak ada di daftar aktif Zenex (hits = 0)
        seen = {(r["service"], r["range"].upper()) for r in out}
        names = {r["service"]: r["service_name"] for r in out}
        for svc, rng in config.EXTRA_RANGES:
            prefix = _digits(rng.split("X")[0])
            if not prefix or (svc, rng) in seen:
                continue
            iso, cname = lookup_dial(prefix)
            out.append({"range": rng, "service": svc, "service_name": names.get(svc, svc.upper()),
                        "iso": iso, "country": cname, "hits": 0})
            seen.add((svc, rng))
        self._ranges, self._ranges_at = out, time.time()
        return out

    def services(self):
        agg: dict[str, Service] = {}
        for r in self._active_ranges():
            s = agg.setdefault(r["service"], Service(r["service"], r["service_name"], 0))
            s.stock += r["hits"]
        return sorted(agg.values(), key=lambda s: -s.stock)

    def countries(self, service):
        agg: dict[str, Country] = {}
        for r in self._active_ranges():
            if r["service"] == service:
                c = agg.setdefault(r["iso"], Country(r["iso"], r["country"], 0))
                c.stock += r["hits"]
        return sorted(agg.values(), key=lambda c: -c.stock)

    # ---- ambil nomor ----
    def acquire(self, service, country, count):
        ranges = sorted(
            (r for r in self._active_ranges() if r["service"] == service and r["iso"] == country),
            key=lambda r: -r["hits"],
        )[:5]
        if not ranges:
            raise ProviderError("Range untuk negara ini sedang tidak aktif")
        weights = [max(r["hits"], 1) for r in ranges]
        got: dict[str, Num] = {}
        last_err = None

        def one(_=None):
            rng = random.choices(ranges, weights)[0]["range"]
            return self._request("POST", f"{self.api}/v1/getnum", json={"range": rng, "is_national": False, "remove_plus": False})

        def take(data):
            d = data.get("data") or {}
            full = _digits(d.get("full_number") or d.get("number"))
            if full and full not in got:
                got[full] = Num(d.get("number") or f"+{full}", self.prefix + full)

        # tahap 1: minta semua nomor SEKALIGUS (paralel) → jauh lebih cepat daripada satu-satu
        with ThreadPoolExecutor(max_workers=min(count, 8)) as ex:
            futs = [ex.submit(one) for _ in range(count)]
        for f in futs:
            try:
                take(f.result())
            except ProviderError as e:
                last_err = e
        # tahap 2: lengkapi yang kurang/duplikat/gagal, satu per satu (toleransi seperti sebelumnya)
        for _ in range(count * 2 if got else 3):  # stok kosong total: cukup 3 percobaan lagi, jangan bikin pengguna menunggu lama
            if len(got) >= count:
                break
            try:
                take(one())
            except ProviderError as e:
                last_err = e
        if not got:
            raise last_err or ProviderError("Zenex tidak memberi nomor")
        return list(got.values())

    # ---- OTP ----
    def poll(self, refs):
        try:
            data = self._request("GET", f"{self.api}/v1/numsuccess/info")
        except ProviderError as e:
            self.stats.fail(e)
            raise
        self.stats.ok()
        all_otps = (data.get("data") or {}).get("otps") or []
        self.stats.seen = len(all_otps)
        stamps = []
        for o in all_otps:
            try:
                stamps.append(datetime.fromisoformat(str(o.get("created_at")).replace("Z", "+00:00")).timestamp())
            except ValueError:
                pass
        if stamps:
            self.stats.newest = max(stamps)
        want = {_digits(r): r for r in refs}
        best: dict[str, tuple] = {}
        for o in (data.get("data") or {}).get("otps") or []:
            ref = want.get(_digits(o.get("number")))
            if not ref:
                continue
            nid = str(o.get("nid", ""))
            idx = int(nid.rsplit("_", 1)[1]) if re.search(r"_\d+$", nid) else 0
            key = (str(o.get("created_at") or ""), idx)  # resend OTP → ambil yang terbaru
            if ref not in best or key > best[ref][0]:
                best[ref] = (key, extract_code(o.get("otp", "")), str(o.get("otp", "")), f"{nid}|{key[0]}")
        if len(self._texts) > 5000:  # batasi memori
            self._texts.clear()
        for ref, (_k, _code, text, _sig) in best.items():
            self._texts[ref] = text
        return {ref: Otp(code, sig) for ref, (_k, code, _t, sig) in best.items()}

    def diag(self):
        return [self.stats.line(self.label)]

    def sms_text(self, ref):
        return self._texts.get(ref, "")

    def release(self, refs):
        pass  # API Zenex tidak punya cancel; dokumentasi: jangan batalkan nomor lebih awal

    # ---- Live Traffic ----
    def live_feed(self, limit=10):
        try:
            data = self._request("GET", f"{self.web}/api/v1/global-broadcast")
        except ProviderError as e:
            log.warning("global-broadcast gagal: %s", e)
            return None
        rows = []
        for it in data.get("data") or []:
            ms = it.get("time") or 0
            iso = iso_from_english(str(it.get("country", ""))) or ""
            rows.append(
                {
                    "time": ms / 1000 if ms > 1e11 else ms,
                    "service": str(it.get("service", "")).upper(),
                    "country_iso": iso,
                    "country": name_of_iso(iso) if iso else str(it.get("country", "")).upper(),
                    "number": "+" + _digits(it.get("number")) + ("XXX" if "X" in str(it.get("number", "")).upper() else ""),
                }
            )
        rows.sort(key=lambda r: -r["time"])
        return rows[:limit]


class ZenexMulti(Provider):
    """Beberapa akun Zenex dalam satu provider. Stok/negara sama (satu jaringan Zenex) sehingga katalog diambil dari akun yang
    sehat, TIDAK dijumlahkan. Nomor diambil bergantian antar akun (round-robin) dan pindah ke akun lain bila error/kurang;
    OTP dibaca dari akun pemilik nomor (ref akun ke-2 dst berawalan 'zb:', 'zc:', ...)."""
    PREFIXES = ["", "zb:", "zc:", "zd:", "ze:"]

    def __init__(self, keys: list[str]):
        if not keys:
            raise ProviderError("ZENEX_API_KEY belum diisi di .env")
        self.accounts = [ZenexProvider(k, self.PREFIXES[i], f"Zenex akun {i + 1}") for i, k in enumerate(keys[:len(self.PREFIXES)])]
        self._rr = 0

    def attach_db(self, db):
        for a in self.accounts:
            getattr(a, "attach_db", lambda _d: None)(db)

    def _first(self, fn):
        err = None
        for a in self.accounts:
            try:
                return fn(a)
            except ProviderError as e:
                err = e
                log.warning("%s: %s", a.label, e)
        raise err or ProviderError("Tidak ada akun Zenex")

    def services(self):
        return self._first(lambda a: a.services())

    def countries(self, service):
        return self._first(lambda a: a.countries(service))

    def acquire(self, service, country, count):
        n = len(self.accounts)
        start, self._rr = self._rr % n, self._rr + 1
        got, err = [], None
        for i in range(n):
            a = self.accounts[(start + i) % n]
            if len(got) >= count:
                break
            try:
                got += a.acquire(service, country, count - len(got))
            except ProviderError as e:
                err = e
                log.warning("%s gagal ambil nomor: %s", a.label, e)
        if not got:
            raise err or ProviderError("Zenex tidak memberi nomor")
        return got[:count]

    def _owner(self, ref):
        named = [a for a in self.accounts if a.prefix and ref.startswith(a.prefix)]
        return named[0] if named else self.accounts[0]

    def poll(self, refs):
        parts: dict[int, list[str]] = {}
        for r in refs:
            parts.setdefault(id(self._owner(r)), []).append(r)
        out, err, ok = {}, None, False
        for a in self.accounts:
            rs = parts.get(id(a))
            if not rs:
                continue
            try:
                out.update(a.poll(rs))
                ok = True
            except ProviderError as e:
                err = e
                log.warning("poll %s gagal: %s", a.label, e)
        if err and not ok:
            raise err
        return out

    def sms_text(self, ref):
        return self._owner(ref).sms_text(ref)

    def release(self, refs):
        pass

    def diag(self):
        return [ln for a in self.accounts for ln in a.diag()]

    def live_feed(self, limit=10):
        for a in self.accounts:
            rows = a.live_feed(limit)
            if rows is not None:
                return rows
        return None


class CompositeProvider(Provider):
    """Gabungan beberapa provider. Katalog (layanan/negara/stok) digabung; nomor diambil dari provider
    menurut urutan prioritas; OTP/release dirutekan ke provider asal nomor lewat awalan ref."""

    def __init__(self, providers: list[Provider]):
        self.providers = providers
        self.timing: dict[str, tuple] = {}     # "Nama jenis" -> (detik, waktu); ditampilkan di /diag untuk mencari yang lambat

    def _timed(self, p, kind, fn):
        t0 = time.time()
        try:
            return fn()
        finally:
            dt = time.time() - t0
            name = getattr(p, "label", type(p).__name__)
            self.timing[f"{name} {kind}"] = (dt, time.time())
            if dt > 3:
                log.warning("LAMBAT: %s %s butuh %.1f dtk", name, kind, dt)

    def attach_db(self, db):
        for p in self.providers:
            getattr(p, "attach_db", lambda _d: None)(db)

    def _each(self, fn):
        """Panggil fn(p) di tiap provider; error satu provider tidak mematikan yang lain."""
        out, err = [], None
        for p in self.providers:
            try:
                out.append(fn(p))
            except ProviderError as e:
                err = e
                log.warning("%s: %s", type(p).__name__, e)
        if not out and err:
            raise err
        return out

    CATALOG_STALE = 1800.0  # detik: katalog lama masih dipakai bila sebuah provider sedang error

    def _catalog(self, key, call):
        """Ambil katalog tiap provider. Bila satu provider gagal tapi pernah berhasil <30 menit lalu, pakai hasil terakhirnya
        supaya daftar tidak tiba-tiba kehilangan stok provider itu (mis. hanya tampil stok iVAS tanpa Zenex)."""
        if not hasattr(self, "_cat"):
            self._cat = {}
        out, err = [], None
        for p in self.providers:
            k = (id(p), key)
            try:
                res = self._timed(p, "daftar", lambda: call(p))
                self._cat[k] = (time.time(), res)
                out.append(res)
            except ProviderError as e:
                err = e
                old = self._cat.get(k)
                if old and time.time() - old[0] < self.CATALOG_STALE:
                    log.warning("%s: %s — memakai daftar terakhir (%ds lalu)", type(p).__name__, e, time.time() - old[0])
                    out.append(old[1])
                else:
                    log.warning("%s: %s", type(p).__name__, e)
        if not out and err:
            raise err
        return out

    def services(self):
        agg: dict[str, Service] = {}
        for lst in self._catalog("svc", lambda p: p.services()):
            for s in lst:
                a = agg.setdefault(s.code, Service(s.code, s.name, 0))
                a.stock += s.stock
        return sorted(agg.values(), key=lambda s: -s.stock)

    def countries(self, service):
        agg: dict[str, Country] = {}
        for lst in self._catalog(("cty", service), lambda p: p.countries(service)):
            for c in lst:
                a = agg.setdefault(c.code, Country(c.code, c.name, 0))
                a.stock += c.stock
        return sorted(agg.values(), key=lambda c: -c.stock)

    def acquire(self, service, country, count):
        got, err = [], None
        for p in self.providers:          # urutan PROVIDER = prioritas (stok sendiri dulu, API berbayar sebagai pelengkap)
            if len(got) >= count:
                break
            try:
                got += self._timed(p, "ambil nomor", lambda: p.acquire(service, country, count - len(got)))
            except ProviderError as e:
                err = e
        if not got:
            raise err or ProviderError("Stok nomor habis untuk negara ini")
        return got

    def _owner(self, ref):
        named = [p for p in self.providers if p.ref_prefix and ref.startswith(p.ref_prefix)]
        return named[0] if named else next((p for p in self.providers if not p.ref_prefix), self.providers[0])

    def _split(self, refs):
        parts: dict[int, list[str]] = {}
        for r in refs:
            parts.setdefault(id(self._owner(r)), []).append(r)
        return [(p, parts[id(p)]) for p in self.providers if id(p) in parts]

    def poll(self, refs):
        out, err, ok = {}, None, False
        for p, rs in self._split(refs):
            try:
                out.update(p.poll(rs))
                ok = True
            except ProviderError as e:
                err = e
                log.warning("poll %s gagal: %s", type(p).__name__, e)
        if err and not ok:
            raise err
        return out

    def release(self, refs):
        for p, rs in self._split(refs):
            p.release(rs)

    def sms_text(self, ref):
        return self._owner(ref).sms_text(ref)

    def diag(self):
        out = [ln for p in self.providers for ln in p.diag()]
        now = time.time()
        rows = [f"{k} {v[0]:.1f} dtk" + (" 🐢" if v[0] > 3 else "") for k, v in sorted(self.timing.items()) if now - v[1] < 3600]
        if rows:
            out.append("⏱ Waktu respon terakhir: " + " • ".join(rows))
        return out

    def pool_stock(self):
        out: dict = {}
        for p in self.providers:
            for k, (name, n) in p.pool_stock().items():
                out[k] = (out[k][0] if k in out else name, (out[k][1] if k in out else 0) + n)
        return out

    def live_feed(self, limit=10):
        for p in self.providers:
            rows = p.live_feed(limit)
            if rows is not None:
                return rows
        return None


def make_provider() -> Provider:
    names = [x.strip().lower() for x in config.PROVIDER.split(",") if x.strip()]
    made = []
    for n in names:
        if n == "mock":
            made.append(MockProvider())
        elif n == "zenex":
            keys = config.ZENEX_API_KEYS
            made.append(ZenexMulti(keys) if len(keys) > 1 else ZenexProvider())
        elif n == "ivas":
            from ivas import IvasProvider  # impor lambat: ivas.py mengimpor modul ini
            from ivas import IvasProvider as _Iv
            keys = config.IVAS_API_KEYS or [""]
            if len(keys) == 1:
                made.append(IvasProvider())
            else:  # beberapa akun iVAS: tiap akun = provider sendiri (batas permintaan sendiri), stok dijumlahkan oleh CompositeProvider
                for i, k in enumerate(keys[:len(_Iv.PREFIXES)]):
                    made.append(IvasProvider(api_key=k, prefix=_Iv.PREFIXES[i], label=f"iVAS akun {i + 1}"))
        elif n == "smscash":
            from smscash import SmsCashProvider  # impor lambat: smscash.py mengimpor modul ini
            made.append(SmsCashProvider())
        else:
            raise ProviderError(f"PROVIDER tidak dikenal: {n}")
    if not made:
        raise ProviderError("PROVIDER kosong")
    return made[0] if len(made) == 1 else CompositeProvider(made)
