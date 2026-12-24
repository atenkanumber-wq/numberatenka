"""Provider iVAS SMS (Developer API v1) — model STOK NOMOR.

API iVAS hanya MEMBACA akun Anda (tidak ada endpoint "minta nomor"):
  GET /numbers   → nomor yang ditugaskan ke akun   (tambah nomor lewat portal: Testing → Test numbers → Add numbers)
  GET /messages  → SMS masuk ke nomor-nomor itu, terbaru dulu (tanpa ID)
Auth: Authorization: Bearer sk_live_…   Batas: 10 permintaan/menit untuk SELURUH akun (429 + Retry-After).

Cara kerja di bot:
  - stok = nomor di akun yang tidak sedang dipakai sesi lain (dan sudah lewat masa pendinginan)
  - acquire  = ambil N nomor bebas, dikunci untuk satu pengguna
  - poll     = SMS terbaru per nomor yang diterima SETELAH nomor itu diambil (SMS lama pengguna sebelumnya diabaikan)
  - ref nomor = "iv:<digit>@<waktu_ambil>" sehingga tetap benar setelah bot restart
"""
import hashlib
import json
import logging
import os
import random
import re
import threading
import time
from datetime import datetime, timedelta, timezone

import requests

import config
from countries import lookup_dial
from providers import Country, Num, Otp, Provider, ProviderError, Service, Stats, extract_code

log = logging.getLogger("ivas")

PREFIX = "iv:"

# Nama layanan untuk SEMUA nomor di akun iVAS (API iVAS tidak memberi tahu layanan tiap nomor).
# Ubah di sini, mis. ["shopee"] atau ["whatsapp", "shopee"] (nomor muncul di semua layanan yang ditulis).
# Kosongkan ([]) untuk memakai IVAS_SERVICES dari config/.env.
LAYANAN_IVAS = ["whatsapp", "shopee", "google", "telegram", "tiktok", "instagram"]


def _services() -> list:
    return [x.strip().lower() for x in LAYANAN_IVAS if x.strip()] or list(config.IVAS_SERVICES)


# Pemetaan range -> layanan (opsional). API iVAS tidak memberi tahu layanan tiap nomor, jadi pembedanya adalah NAMA RANGE.
# File ivas_layanan.json (satu folder dengan ivas.py), dibaca ulang otomatis saat file berubah:
#   {"shopee": ["INDONESIA 117778"], "whatsapp": ["INDONESIA 52330"], "lainnya": ["whatsapp"]}
# Pola = nama range persis (huruf besar/kecil bebas) atau awalan nomor (angka saja, mis. "62812").
# Nomor yang range-nya tidak terdaftar mengikuti "lainnya"; kalau "lainnya" tidak ada, muncul di SEMUA layanan.
MAP_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ivas_layanan.json")
_map_cache = {"mtime": None, "data": {}}


def _load_map() -> dict:
    try:
        mt = os.path.getmtime(MAP_FILE)
    except OSError:
        _map_cache.update(mtime=None, data={})
        return {}
    if _map_cache["mtime"] != mt:
        try:
            with open(MAP_FILE, encoding="utf-8") as f:
                raw = json.load(f)
            data = {str(k).strip().lower(): [str(x).strip().lower() for x in (v if isinstance(v, list) else [v]) if str(x).strip()]
                    for k, v in raw.items() if not str(k).startswith("_")}
        except (OSError, ValueError, AttributeError) as e:
            log.warning("iVAS: ivas_layanan.json tidak terbaca (%s), pemetaan dilewati", e)
            data = {}
        _map_cache.update(mtime=mt, data=data)
    return _map_cache["data"]


HELD: set = set()          # range baru yang menunggu dipilihkan layanannya oleh admin (disembunyikan dari pengguna); diisi bot
_map_lock = threading.Lock()


def range_mapped(r: str) -> bool:
    """True bila nama range sudah ditulis di salah satu layanan pada ivas_layanan.json."""
    rl = str(r).strip().lower()
    return any(rl in pats for k, pats in _load_map().items() if k != "lainnya")


def assign_range(r: str, service: str) -> None:
    """Simpan range ke layanan di ivas_layanan.json (range dipindahkan bila sebelumnya di layanan lain).
    service tidak dikenal / "*" = hanya lepas dari semua layanan (ikuti aturan umum)."""
    rl = str(r).strip().lower()
    with _map_lock:
        try:
            with open(MAP_FILE, encoding="utf-8") as f:
                raw = json.load(f)
            if not isinstance(raw, dict):
                raw = {}
        except (OSError, ValueError):
            raw = {}
        for k, v in list(raw.items()):
            if str(k).startswith("_") or str(k).lower() == "lainnya":
                continue
            lst = v if isinstance(v, list) else [v]
            raw[k] = [x for x in lst if str(x).strip().lower() != rl]
        if service in _services():
            raw.setdefault(service, [])
            if not isinstance(raw[service], list):
                raw[service] = [raw[service]]
            raw[service].append(str(r).strip())
        tmp = MAP_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(raw, f, ensure_ascii=False, indent=2)
        os.replace(tmp, MAP_FILE)
        _map_cache["mtime"] = None


def _svcs_of(n: dict) -> list:
    """Layanan tempat nomor ini ditawarkan."""
    if str(n.get("range", "")) in HELD:
        return []
    allsvc, m = _services(), _load_map()
    rng, dg = str(n.get("range", "")).lower(), n["digits"]
    hit = [sv for sv in allsvc if any(p == rng or (p.isdigit() and dg.startswith(p)) for p in m.get(sv, []))]
    if hit:
        return hit
    return [sv for sv in m.get("lainnya", []) if sv in allsvc] or allsvc


def _digits(s) -> str:
    return re.sub(r"\D", "", str(s or ""))


def _ts(s) -> float:
    """'2026-11-24T10:40:50+00:00' / '...Z' → epoch. Gagal baca → 0."""
    try:
        dt = datetime.fromisoformat(str(s).strip().replace("Z", "+00:00").replace(" ", "T", 1))
    except ValueError:
        return 0.0
    if dt.tzinfo is None:              # tanpa zona waktu → anggap UTC (bukan jam server)
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _alt(d: str) -> str:
    """Pantai Gading: SMS kadang tercatat format lama 8 digit (225 05 74882674 → 225 74882674)."""
    return "225" + d[5:] if d.startswith("2250") and len(d) == 13 else ""


class IvasProvider(Provider):
    ref_prefix = PREFIX
    PREFIXES = [PREFIX, "iw:", "ix:", "iy:", "iz:"]   # awalan ref per akun (tanpa angka): akun 1 = iv:, akun 2 = iw:, ...

    def __init__(self, autostart: bool = True, api_key: str | None = None, prefix: str = PREFIX, label: str = "iVAS"):
        api_key = config.IVAS_API_KEY if api_key is None else api_key
        if not api_key:
            raise ProviderError("IVAS_API_KEY belum diisi di .env")
        self.ref_prefix, self.label = prefix, label
        self.api = config.IVAS_API_BASE.rstrip("/")
        self.http = requests.Session()
        self.http.headers.update({"Authorization": f"Bearer {api_key}", "Accept": "application/json"})
        self._gate_lock = threading.Lock()      # satu antrean permintaan → patuh batas 10/menit
        self._last_req = 0.0
        self._blocked_until = 0.0               # setelah 429
        self._lock = threading.Lock()
        self._acq_lock = threading.Lock()
        self._pool: list[dict] = []             # {"digits","iso","country","range"}
        self._pool_at = 0.0
        self._ready = threading.Event()
        self._busy_src = lambda cooldown: set()
        self._reserved: dict[str, float] = {}   # digit → sampai kapan (celah antara acquire dan tersimpan di DB)
        self._msgs: list[dict] = []
        self._msgs_at = 0.0
        self._texts: dict[str, str] = {}
        self.stats, self.nstats = Stats(), Stats()   # /messages dan /numbers
        self.stop = threading.Event()
        if autostart:
            try:
                self.refresh_numbers()
            except ProviderError as e:
                log.warning("iVAS: daftar nomor awal gagal: %s", e)
            threading.Thread(target=self._numbers_loop, daemon=True, name="ivas-numbers").start()

    def attach_db(self, db):
        self._busy_src = db.busy_numbers

    # ---- HTTP (satu pintu, patuh batas laju) ----
    def _get(self, path: str, params: dict | None = None) -> dict:
        if time.time() < self._blocked_until:
            raise ProviderError("iVAS sedang membatasi permintaan, coba lagi sebentar.")
        with self._gate_lock:
            wait = self._last_req + config.IVAS_MIN_GAP - time.time()
            if wait > 0:
                time.sleep(wait)
            self._last_req = time.time()
            try:
                r = self.http.get(f"{self.api}{path}", params=params, timeout=20)
            except requests.RequestException as e:
                raise ProviderError(f"Tidak bisa menghubungi iVAS ({type(e).__name__})")
        try:
            data = r.json()
        except ValueError:
            raise ProviderError(f"Respon iVAS tidak valid (HTTP {r.status_code})")
        if r.status_code == 429:
            try:
                delay = float(r.headers.get("Retry-After") or (data.get("error") or {}).get("retry_after") or 30)
            except (TypeError, ValueError):
                delay = 30.0
            self._blocked_until = time.time() + delay
            raise ProviderError("iVAS sedang membatasi permintaan, coba lagi sebentar.")
        if not r.ok or not isinstance(data, dict) or data.get("success") is False:
            err = data.get("error") if isinstance(data, dict) else None
            code = (err or {}).get("code", "") if isinstance(err, dict) else ""
            if r.status_code == 401 or code == "UNAUTHORIZED":
                raise ProviderError("iVAS: API key salah atau sudah dihapus.")
            if r.status_code == 403 or code == "API_DISABLED":
                raise ProviderError("iVAS: akses API belum diaktifkan untuk akun ini.")
            msg = (err or {}).get("message") if isinstance(err, dict) else None
            raise ProviderError(f"iVAS: {msg or code or 'HTTP ' + str(r.status_code)}")
        return data

    # ---- daftar nomor akun ----
    def refresh_numbers(self):
        try:
            self._refresh_numbers()
        except ProviderError as e:
            self.nstats.fail(e)
            raise
        self.nstats.ok()

    def _refresh_numbers(self):
        """Ambil SEMUA nomor akun. Terus minta halaman berikutnya sampai kosong / tidak ada nomor baru / total API tercapai,
        jadi tetap lengkap walau server membatasi per_page lebih kecil dari yang diminta."""
        pool, seen, page, per, total = [], set(), 1, 100, None
        while page <= 200:
            data = self._get("/numbers", {"per_page": per, "page": page})
            rows = data.get("data") or []
            if rows and page == 1 and isinstance(rows[0], dict):
                self._num_keys = sorted(rows[0].keys())
            pg = data.get("pagination") or {}
            for k in ("total", "total_items", "total_count", "count"):
                if str(pg.get(k) or "").isdigit():
                    total = int(pg[k])
                    break
            new = 0
            for it in rows:
                d = _digits(it.get("number"))
                if not d or d in seen:
                    continue
                seen.add(d)
                new += 1
                iso, cname = lookup_dial(d)
                pool.append({"digits": d, "iso": iso, "country": cname, "range": str(it.get("range_name") or "")})
            last = pg.get("total_pages") or pg.get("last_page") or pg.get("pages")
            if not rows or new == 0:
                break
            if last and str(last).isdigit() and page >= int(last):
                break
            if total and len(seen) >= total:
                break
            page += 1
        self._api_total, self._api_pages = total, page
        with self._lock:
            self._pool, self._pool_at = pool, time.time()
        self._ready.set()
        log.info("iVAS: %d nomor di akun (total menurut API: %s, halaman dibaca: %d)", len(pool), total, page)

    def _numbers_loop(self):
        while not self.stop.wait(config.IVAS_NUMBERS_TTL):
            try:
                self.refresh_numbers()
            except ProviderError as e:
                log.warning("iVAS: penyegaran nomor gagal: %s", e)

    def _free(self, wait: bool = True) -> list[dict]:
        """Nomor yang bebas dipakai sekarang. wait=False: jangan menunggu muat awal (untuk diagnosa)."""
        if wait:
            self._ready.wait(15)
        busy = self._busy_src(config.IVAS_REUSE_COOLDOWN)
        now = time.time()
        with self._lock:
            self._reserved = {d: t for d, t in self._reserved.items() if t > now}
            return [n for n in self._pool if n["digits"] not in busy and n["digits"] not in self._reserved]

    # ---- katalog ----
    def services(self):
        cnt = {sv: 0 for sv in _services()}
        for n in self._free():
            for sv in _svcs_of(n):
                cnt[sv] += 1
        return [Service(sv, sv.upper(), c) for sv, c in cnt.items() if c]

    def countries(self, service):
        if service not in _services():
            return []
        agg: dict[str, Country] = {}
        for n in self._free():
            if service not in _svcs_of(n):
                continue
            c = agg.setdefault(n["iso"], Country(n["iso"], n["country"], 0))
            c.stock += 1
        return sorted(agg.values(), key=lambda c: -c.stock)

    def range_stats(self) -> dict:
        """{nama_range: (jumlah_nomor, iso)} untuk SEMUA nomor di akun ini (termasuk yang disembunyikan)."""
        with self._lock:
            pool = list(self._pool)
        out: dict = {}
        for n in pool:
            r = n["range"] or "?"
            c = out.get(r, (0, n["iso"]))
            out[r] = (c[0] + 1, c[1])
        return out

    def pool_stock(self):
        """Total nomor di akun per (layanan, negara) — termasuk yang sedang dipakai (untuk deteksi stok bertambah)."""
        with self._lock:
            pool = list(self._pool)
        counts: dict = {}
        for n in pool:
            for svc in _svcs_of(n):
                counts[(svc, n["iso"])] = counts.get((svc, n["iso"]), 0) + 1
        return {k: (k[0].upper(), c) for k, c in counts.items()}

    # ---- ambil nomor ----
    def acquire(self, service, country, count):
        if service not in _services():
            raise ProviderError("Layanan ini tidak tersedia di iVAS")
        with self._acq_lock:  # pilih + kunci sekaligus: dua pengguna tidak boleh mendapat nomor yang sama
            cand = [n for n in self._free() if n["iso"] == country and service in _svcs_of(n)]
            if not cand:
                raise ProviderError("Stok nomor iVAS untuk negara ini habis")
            picked = random.sample(cand, min(count, len(cand)))
            now = time.time()
            with self._lock:
                for n in picked:
                    self._reserved[n["digits"]] = now + 120
        return [Num(f"+{n['digits']}", f"{self.ref_prefix}{n['digits']}@{int(now)}") for n in picked]

    # ---- OTP ----
    def _recent_messages(self) -> list[dict]:
        if self._msgs_at and time.time() - self._msgs_at < config.IVAS_POLL_MIN:
            return self._msgs
        today = datetime.now(timezone.utc).date()
        base = {"start_date": (today - timedelta(days=1)).isoformat(), "end_date": today.isoformat(), "per_page": 200}
        rows: list[dict] = []
        seen: set[str] = set()
        try:
            # Baca SEMUA halaman SMS (seperti /numbers). Satu halaman 200 SMS bisa tidak memuat SMS terbaru
            # untuk nomor tertentu saat stok ramai, sehingga kiriman ulang kode kadang tidak terlihat.
            page, total = 1, None
            while page <= 10:
                data = self._get("/messages", {**base, "page": page})
                batch = data.get("data") or []
                pg = data.get("pagination") or {}
                for k in ("total", "total_items", "total_count", "count"):
                    if str(pg.get(k) or "").isdigit():
                        total = int(pg[k])
                        break
                new = 0
                for m in batch:
                    if not isinstance(m, dict):
                        continue
                    key = str((m.get("id"), m.get("number"), m.get("received_at"), m.get("message")))
                    if key in seen:
                        continue
                    seen.add(key)
                    rows.append(m)
                    new += 1
                last = pg.get("total_pages") or pg.get("last_page") or pg.get("pages")
                if not batch or new == 0:
                    break
                if last and str(last).isdigit() and page >= int(last):
                    break
                if total and len(rows) >= total:
                    break
                page += 1
            else:
                log.warning("iVAS: SMS lebih dari 10 halaman, sisanya tidak dibaca")
        except ProviderError as e:
            self.stats.fail(e)
            if self._msgs:
                log.warning("iVAS: /messages gagal, memakai data terakhir")
                return self._msgs
            raise
        self._msgs, self._msgs_at = rows, time.time()
        self.stats.ok()
        self.stats.seen = len(rows)
        stamps = [_ts(m.get("received_at")) for m in rows]
        self.stats.newest = max(stamps) if stamps else 0.0
        return self._msgs

    def poll(self, refs):
        want = {}
        for r in refs:
            if r.startswith(self.ref_prefix) and "@" in r:
                d, _, since = r[len(self.ref_prefix):].partition("@")
                try:
                    want[d] = (r, float(since))
                except ValueError:
                    continue
        if not want:
            return {}
        alias = {_alt(d): d for d in want if _alt(d)}
        best: dict[str, tuple[float, str]] = {}
        for m in self._recent_messages():
            d = _digits(m.get("number"))
            if d not in want:
                d = alias.get(d) or (_alt(d) if _alt(d) in want else d)
            if d not in want:
                continue
            t = _ts(m.get("received_at"))
            if t < want[d][1] - 5:        # SMS sebelum nomor ini diambil → milik pengguna lama
                self._old_skipped = getattr(self, "_old_skipped", 0) + 1
                continue
            if d not in best or t > best[d][0]:
                best[d] = (t, str(m.get("message") or ""), str(m.get("received_at") or ""))
        out = {}
        if len(self._texts) > 5000:
            self._texts.clear()
        for d, (_t, text, stamp) in best.items():
            ref = want[d][0]
            self._texts[ref] = text
            # SMS iVAS tanpa ID: tanda pengenal = waktu terima + sidik isi pesan (SMS baru ber-kode sama tetap terdeteksi)
            out[ref] = Otp(extract_code(text), f"{stamp}|{hashlib.md5(text.encode()).hexdigest()[:8]}")
        return out

    def diag(self):
        free = len(self._free(wait=False)) if self._pool else 0
        blocked = max(0, int(self._blocked_until - time.time()))
        head = (f"{self.label} nomor: {len(self._pool)} di akun, {free} bebas • daftar diperbarui {Stats.ago(self._pool_at)}"
                + (f" • DIBATASI iVAS {blocked} dtk lagi" if blocked else "")
                + (f" • ERROR: {self.nstats.err[:100]}" if self.nstats.errs else ""))
        out = [head, self.stats.line(f"{self.label} pesan")]
        from collections import Counter
        top = Counter((str(m.get("source") or "?"), str(m.get("range_name") or "?")) for m in self._msgs).most_common(6)
        if top:
            out.append("   Asal SMS yang masuk (kemarin+hari ini): " + "; ".join(f"{src} ×{n} • {rng}" for (src, rng), n in top))
        with self._lock:
            pool = list(self._pool)
        have = Counter(n["country"] for n in pool)
        got = Counter(lookup_dial(_digits(m.get("number")))[1] for m in self._msgs)
        if have:
            out.append("   SMS masuk per negara (stok → SMS): " + "; ".join(
                f"{c} {have[c]}→{got.get(c, 0)}" for c, _n in have.most_common(8)))
        rc = Counter(n["range"] or "?" for n in pool)
        src: dict = {}
        for m in self._msgs:
            src.setdefault(str(m.get("range_name") or "?"), Counter())[str(m.get("source") or "?")] += 1
        if rc:
            out.append("   Range di akun (nama • nomor • SMS dari): " + "; ".join(
                f"{r} • {c} • {', '.join(src[r]) if r in src else '-'}" for r, c in rc.most_common(8)))
        if getattr(self, "_api_pages", None):
            out.append(f"   Nomor terbaca bot: {len(pool)} • total menurut API: {getattr(self, '_api_total', None) or '-'} • halaman dibaca: {self._api_pages}")
        if getattr(self, "_num_keys", None):
            out.append("   Kolom data nomor dari API: " + ", ".join(self._num_keys))
        skipped = getattr(self, "_old_skipped", 0)
        if skipped:
            out.append(f"   SMS diabaikan karena lebih lama dari waktu ambil nomor: {skipped}")
        return out

    def sms_text(self, ref):
        return self._texts.get(ref, "")

    def release(self, refs):
        pass  # nomor tetap di akun; bebas lagi lewat DB (sesi ditutup + masa pendinginan)
