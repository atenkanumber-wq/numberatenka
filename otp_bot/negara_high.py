"""Negara HIGH OTP di iVAS SMS: penentuan level tiap negara dan pemilihan range yang dipasang otomatis.

Murni logika (tanpa jaringan dan tanpa DB) supaya mudah diuji. bot.py yang mengambil data dan menjalankannya.

Level dihitung dari jumlah OTP (SMS berkode) per negara dalam WINDOW_SECONDS terakhir, dibanding total semua negara:
  HIGH   : ≥ HIGH_SHARE dari total DAN ≥ HIGH_MIN OTP
  MEDIUM : ≥ MED_SHARE dari total DAN ≥ MED_MIN OTP
  LOW    : selebihnya (termasuk negara yang punya nomor tetapi belum ada OTP)
"""

WINDOW_SECONDS = 3600      # jendela hitung: 60 menit terakhir
HIGH_SHARE = 0.15
HIGH_MIN = 5
MED_SHARE = 0.05
MED_MIN = 2
CHECK_SECONDS = 120        # seberapa sering bot memeriksa negara HIGH untuk pemasangan otomatis
AUTO_SERVICE = "whatsapp"  # layanan tujuan range negara HIGH yang dipasang otomatis

HIGH, MEDIUM, LOW = "HIGH", "MEDIUM", "LOW"
_ORDER = {HIGH: 0, MEDIUM: 1, LOW: 2}


def level_of(n: int, total: int) -> str:
    share = n / total if total else 0.0
    if n >= HIGH_MIN and share >= HIGH_SHARE:
        return HIGH
    if n >= MED_MIN and share >= MED_SHARE:
        return MEDIUM
    return LOW


def classify(counts: dict, accounts) -> list[dict]:
    """counts: {kode_iso: jumlah OTP dalam jendela}. accounts: kode_iso yang punya nomor di akun (boleh 0 OTP).
    Hasil: [{iso, n, share, level}] urut HIGH → MEDIUM → LOW, lalu jumlah OTP terbanyak."""
    total = sum(counts.values())
    keys = set(counts) | {a for a in accounts if a is not None}
    rows = []
    for k in keys:
        n = int(counts.get(k, 0))
        rows.append({"iso": k, "n": n, "share": (n / total) if total else 0.0, "level": level_of(n, total)})
    rows.sort(key=lambda r: (_ORDER[r["level"]], -r["n"], r["iso"]))
    return rows


def auto_ranges(ranges: dict, held, high_isos) -> list[str]:
    """ranges: {nama_range: kode_iso} dari akun. held: range yang sedang menunggu keputusan admin.
    Kembalikan range (urut) yang negaranya HIGH dan belum dipilihkan layanannya — ini yang dipasang otomatis."""
    held = set(held)
    high = set(high_isos)
    return sorted(r for r, iso in ranges.items() if iso in high and r in held)
