"""Provider SMScash (API kompatibel SMS-Activate, https://docs.smscash.org).

Pakai di .env:   PROVIDER=zenex,smscash      (urutan = prioritas pengambilan nomor)
                 SMSCASH_API_KEY=sms_xxxxxxxx   (dari dashboard SMScash -> API -> Kunci API)
Opsional:        SMSCASH_API_BASE   (bawaan: https://smscash.org/sms-activate/stubs/handler_api.php)
                 SMSCASH_CACHE_SECONDS (bawaan 60)   SMSCASH_MAX_PARALLEL (bawaan 6)

Catatan layanan: nomor SMScash berlaku 20 menit dan SMS dicek tiap ~10 detik (aturan SMScash).
"""
import json
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import requests

from providers import Country, Num, Otp, Provider, ProviderError, Service, Stats, extract_code, _digits

log = logging.getLogger("smscash")

API_BASE = os.getenv("SMSCASH_API_BASE", "https://smscash.org/sms-activate/stubs/handler_api.php")
CACHE_SECONDS = float(os.getenv("SMSCASH_CACHE_SECONDS", "60"))
MAX_PARALLEL = max(1, int(os.getenv("SMSCASH_MAX_PARALLEL", "6")))
REF_PREFIX = "sc:"

# Teks error dari SMScash (HTTP 200 + teks biasa) -> pesan untuk pengguna
_ERRORS = {
    "BAD_KEY": "API key SMScash salah atau sudah dicabut",
    "BAD_ACTION": "Aksi tidak didukung SMScash",
    "BAD_SERVICE": "Layanan ini tidak tersedia di SMScash",
    "WRONG_SERVICE": "Layanan ini tidak tersedia di SMScash",
    "BAD_COUNTRY": "Negara ini tidak tersedia di SMScash",
    "BAD_REQUEST": "Permintaan ditolak SMScash",
    "NO_NUMBERS": "Stok nomor habis untuk negara ini",
    "NO_BALANCE": "Saldo SMScash tidak cukup",
    "NO_ACTIVATION": "Nomor tidak ditemukan di SMScash",
    "BANNED": "Akun SMScash diblokir",
    "ERROR_SQL": "Server SMScash sedang bermasalah",
    "ALLOCATION_UNCERTAIN": "SMScash belum memastikan nomor (coba lagi)",
}


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(name or "").lower())


class SmsCashProvider(Provider):
    ref_prefix = REF_PREFIX

    def __init__(self, api_key: str | None = None, prefix: str = REF_PREFIX, label: str = "SMScash"):
        api_key = os.getenv("SMSCASH_API_KEY", "").strip() if api_key is None else api_key
        if not api_key:
            raise ProviderError("SMSCASH_API_KEY belum diisi di .env")
        self.api_key, self.ref_prefix, self.label = api_key, prefix, label
        self.api = API_BASE
        self.http = requests.Session()
        self.stats = Stats()
        self._lock = threading.Lock()
        self._svc: dict = {}        # code SMScash -> (kode bot, nama)
        self._svc_at = 0.0
        self._cty: dict = {}        # iso -> (id SMScash, nama)
        self._cty_at = 0.0
        self._prices: dict = {}     # {country_id: {service_code: count}}
        self._prices_at = 0.0
        self._texts: dict[str, str] = {}
        self._thread = None
        self._waited = False
        self._last_err = None
        self._ready = threading.Event()

    # ---- HTTP ----
    def _call(self, action: str, tries: int = 2, **params) -> str:
        data = {"api_key": self.api_key, "action": action}
        data.update({k: v for k, v in params.items() if v is not None})
        r = None
        for attempt in range(tries):
            try:
                r = self.http.post(self.api, data=data, timeout=(4, 8))
                break
            except requests.RequestException as e:
                if attempt == tries - 1:
                    err = ProviderError(f"Tidak bisa menghubungi SMScash ({type(e).__name__})")
                    self.stats.fail(err)
                    raise err
                time.sleep(0.5)
        if r.status_code >= 500:
            err = ProviderError(f"SMScash sedang bermasalah (HTTP {r.status_code})")
            self.stats.fail(err)
            raise err
        self.stats.ok()
        text = (r.text or "").strip()
        head = text.split(":", 1)[0].strip()
        if head in _ERRORS:
            err = ProviderError("SMScash: " + _ERRORS[head])
            if head in ("BAD_KEY", "BANNED"):
                self.stats.fail(err)
            raise err
        return text

    def _json(self, action: str, **params):
        text = self._call(action, tries=1, **params)
        try:
            return json.loads(text)
        except ValueError:
            raise ProviderError("SMScash: balasan tidak dikenal (" + text[:60] + ")")

    # ---- katalog: SELALU dibaca dari cache; pembaruan jalan di thread latar belakang supaya menu bot tidak pernah menunggu SMScash ----
    def _load_services(self):
        data = self._json("getServicesList")
        items = data.get("services") if isinstance(data, dict) else data
        out = {}
        for it in items or []:
            code, name = str(it.get("code", "")).strip(), str(it.get("name", "")).strip()
            if code and name:
                out[code] = (_norm(name) or code, name.upper())
        if out:
            self._svc, self._svc_at = out, time.time()

    def _load_countries(self):
        from countries import iso_from_english, name_of_iso
        data = self._json("getCountries")
        out = {}
        rows = data.values() if isinstance(data, dict) else data
        for it in rows or []:
            if not isinstance(it, dict) or not it.get("visible", 1):
                continue
            cid, eng = it.get("id"), str(it.get("eng") or "")
            iso = iso_from_english(eng)
            if cid is None or not iso:
                continue
            out[iso] = (str(cid), name_of_iso(iso) or eng.upper())
        if out:
            self._cty, self._cty_at = out, time.time()

    def _load_prices_now(self):
        data = self._json("getPrices")
        out = {}
        for cid, svcs in (data.items() if isinstance(data, dict) else []):
            if not isinstance(svcs, dict):
                continue
            for scode, info in svcs.items():
                try:
                    n = int((info or {}).get("count") or 0)
                except (TypeError, ValueError):
                    n = 0
                out.setdefault(str(cid), {})[scode] = n
        self._prices, self._prices_at = out, time.time()

    def _refresh(self):
        now = time.time()
        if not self._svc or now - self._svc_at > 3600:
            self._load_services()
        if not self._cty or now - self._cty_at > 3600:
            self._load_countries()
        self._load_prices_now()

    def _loop(self):
        while True:
            try:
                self._refresh()
                self._last_err = None
            except Exception as e:
                self._last_err = e
                log.warning("pembaruan katalog SMScash gagal: %s", e)
            self._ready.set()
            time.sleep(CACHE_SECONDS)

    def _wait_catalog(self):
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self._loop, daemon=True, name="smscash-katalog")
                self._thread.start()
        if not self._ready.is_set() and not self._waited:
            self._waited = True
            self._ready.wait(3.0)     # hanya SEKALI (panggilan pertama); selanjutnya langsung dari cache
        if not self._prices and isinstance(self._last_err, ProviderError):
            raise self._last_err      # belum pernah berhasil memuat katalog: tampilkan penyebabnya (mis. API key salah)

    def services(self):
        self._wait_catalog()
        agg: dict[str, Service] = {}
        for svcs in list(self._prices.values()):
            for scode, n in svcs.items():
                code, name = self._svc.get(scode, (_norm(scode), scode.upper()))
                s = agg.setdefault(code, Service(code, name, 0))
                s.stock += n
        return sorted(agg.values(), key=lambda s: -s.stock)

    def _scode(self, service: str) -> str | None:
        for scode, (code, _n) in list(self._svc.items()):
            if code == service:
                return scode
        return None

    def countries(self, service):
        self._wait_catalog()
        scode = self._scode(service)
        out = []
        if scode:
            for iso, (cid, name) in list(self._cty.items()):
                n = (self._prices.get(cid) or {}).get(scode, 0)
                if n > 0:
                    out.append(Country(iso, name, n))
        return sorted(out, key=lambda c: -c.stock)

    # ---- ambil nomor ----
    def _one(self, scode: str, cid: str) -> Num:
        text = self._call("getNumberV2", service=scode, country=cid)
        num = aid = None
        if text.startswith("{"):
            try:
                d = json.loads(text)
                aid, num = str(d.get("activationId") or ""), _digits(d.get("phoneNumber"))
            except ValueError:
                pass
        elif text.startswith("ACCESS_NUMBER:"):
            parts = text.split(":")
            if len(parts) >= 3:
                aid, num = parts[1], _digits(parts[2])
        if not aid or not num:
            raise ProviderError("SMScash: " + (text[:80] or "balasan kosong"))
        try:
            self._call("setStatus", id=aid, status=1)     # ACCESS_READY: SMS siap diterima (kegagalan tidak fatal)
        except ProviderError:
            pass
        return Num("+" + num, self.ref_prefix + aid)

    def acquire(self, service, country, count):
        self._wait_catalog()
        scode = self._scode(service)
        cid = (self._cty.get(country) or (None,))[0]
        if not scode or not cid:
            raise ProviderError("Layanan/negara ini tidak ada di SMScash")
        got, last = {}, None
        with ThreadPoolExecutor(max_workers=min(count, MAX_PARALLEL)) as ex:
            futs = [ex.submit(self._one, scode, cid) for _ in range(count)]
        for f in futs:
            try:
                n = f.result()
                got[n.ref] = n
            except ProviderError as e:
                last = e
        if not got:
            raise last or ProviderError("SMScash tidak memberi nomor")
        return list(got.values())

    # ---- OTP ----
    def _aid(self, ref: str) -> str:
        return ref[len(self.ref_prefix):] if ref.startswith(self.ref_prefix) else ref

    def _status(self, ref: str):
        text = self._call("getStatus", id=self._aid(ref))
        if text.startswith(("STATUS_OK", "STATUS_WAIT_RETRY")) and ":" in text:
            raw = text.split(":", 1)[1].strip()
            return ref, raw
        return ref, None

    def poll(self, refs):
        mine = [r for r in refs if r.startswith(self.ref_prefix)]
        if not mine:
            return {}
        out, errs = {}, 0
        with ThreadPoolExecutor(max_workers=min(len(mine), MAX_PARALLEL)) as ex:
            futs = [ex.submit(self._status, r) for r in mine]
        for f in futs:
            try:
                ref, raw = f.result()
            except ProviderError as e:
                errs += 1
                last = e
                continue
            if raw:
                code = extract_code(raw)
                self._texts[ref] = raw
                out[ref] = Otp(code, f"{ref}|{raw}")
        if errs and errs == len(mine) and not out:
            raise last
        if len(self._texts) > 5000:
            self._texts.clear()
        return out

    def release(self, refs):
        for r in refs:
            if not r.startswith(self.ref_prefix):
                continue
            try:
                self._call("setStatus", id=self._aid(r), status=8)    # ACCESS_CANCEL
            except ProviderError as e:
                log.info("batal nomor %s gagal: %s", r, e)

    def sms_text(self, ref):
        return self._texts.get(ref, "")

    def diag(self):
        return [self.stats.line(self.label)]
