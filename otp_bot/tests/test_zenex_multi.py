"""Beberapa akun Zenex: round-robin, failover, routing OTP per akun, katalog tidak dobel."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import config  # noqa: E402
from providers import Num, ProviderError, ZenexMulti, ZenexProvider, make_provider, Otp  # noqa: E402
fails = []
def check(n, c, e=""):
    print(("PASS " if c else "FAIL ") + n, "" if c else f"-> {e}")
    if not c: fails.append(n)

class Fake(ZenexProvider):
    """ZenexProvider tanpa jaringan: _request dipalsukan."""
    def __init__(self, key, prefix, label, tag):
        super().__init__(key, prefix, label)
        self.tag, self.down, self.otps, self.n = tag, False, {}, 0
    def _request(self, method, url, **kw):
        if self.down: raise ProviderError("Zenex: limit")
        if url.endswith("/v1/active-ranges"):
            return {"data": {"active_ranges": [{"range": "62812XXX", "service": "whatsapp", "hits": 1000}]}}
        if url.endswith("/v1/getnum"):
            self.n += 1
            num = f"62812{self.tag}{self.n:04d}"
            return {"data": {"number": "+" + num, "full_number": num}}
        if url.endswith("/numsuccess/info"):
            return {"data": {"otps": [{"number": k, "otp": f"kode {v}", "nid": "a_1", "created_at": "2026-12-07T00:00:00Z"} for k, v in self.otps.items()]}}
        return {"data": []}

m = ZenexMulti.__new__(ZenexMulti)
m.accounts = [Fake("k1", "", "Zenex akun 1", "1"), Fake("k2", "zb:", "Zenex akun 2", "2")]; m._rr = 0

check("katalog tidak dijumlahkan antar akun", m.services()[0].stock == 1000, m.services())
a1 = m.acquire("whatsapp", "ID", 2); a2 = m.acquire("whatsapp", "ID", 2)
check("Get Number bergantian antar akun", a1[0].ref.startswith("62812") and not a1[0].ref.startswith("zb:") and a2[0].ref.startswith("zb:"), (a1, a2))
m.accounts[0].down = True
a3 = m.acquire("whatsapp", "ID", 2); a4 = m.acquire("whatsapp", "ID", 2)
check("akun 1 error/limit → semua dari akun 2", all(n.ref.startswith("zb:") for n in a3 + a4) and len(a3) == 2, (a3, a4))
m.accounts[0].down = False; m.accounts[1].down = True
a5 = m.acquire("whatsapp", "ID", 3)
check("akun 2 error → semua dari akun 1", len(a5) == 3 and not any(n.ref.startswith("zb:") for n in a5), a5)
m.accounts[0].down = False; m.accounts[1].down = False
m._rr = 0
# jumlah kurang di akun pertama → dilengkapi akun lain
orig = m.accounts[0].acquire
m.accounts[0].acquire = lambda s, c, k: orig(s, c, 1)
a6 = m.acquire("whatsapp", "ID", 3)
check("akun kurang nomor → dilengkapi akun lain", len(a6) == 3 and any(n.ref.startswith("zb:") for n in a6), a6)
m.accounts[0].acquire = orig
m.accounts[0].down = m.accounts[1].down = True
try: m.acquire("whatsapp", "ID", 1); ok = False
except ProviderError: ok = True
check("semua akun gagal → error diteruskan", ok)
m.accounts[0].down = m.accounts[1].down = False

ref1, ref2 = a1[0].ref, a2[0].ref
m.accounts[0].otps = {ref1: "111111"}; m.accounts[1].otps = {ref2[3:]: "222222"}
got = m.poll([ref1, ref2])
check("OTP dibaca dari akun pemilik nomor (ref berprefix)", set(got) == {ref1, ref2} and got[ref1] == "111111" and got[ref2] == "222222", got)
check("poll satu akun mati tidak menghapus OTP akun lain", (setattr(m.accounts[1], "down", True), set(m.poll([ref1, ref2])) == {ref1})[1])
m.accounts[1].down = False
check("sms_text dirutekan ke akun pemilik", "222222" in m.sms_text(ref2) and "111111" in m.sms_text(ref1), (m.sms_text(ref1), m.sms_text(ref2)))
check("diag menampilkan tiap akun", len(m.diag()) == 2 and "akun 1" in m.diag()[0] and "akun 2" in m.diag()[1], m.diag())

from providers import CompositeProvider, MockProvider  # noqa: E402
class IV(MockProvider):
    ref_prefix = "iv:"
comp = CompositeProvider([IV(), m])
check("gabungan ivas+zenex: ref iv: ke iVAS, zb: dan polos ke ZenexMulti",
      comp._owner("iv:6281@1") is comp.providers[0] and comp._owner("zb:628122") is m and comp._owner("628121") is m)
config.ZENEX_API_KEY, config.ZENEX_API_KEYS, config.PROVIDER = "k1", ["k1", "k2", "k3"], "zenex"
mp = make_provider()
check("make_provider: >1 key → ZenexMulti (3 akun)", isinstance(mp, ZenexMulti) and len(mp.accounts) == 3 and [a.prefix for a in mp.accounts] == ["", "zb:", "zc:"])
config.ZENEX_API_KEYS = ["k1"]
check("1 key → ZenexProvider biasa", type(make_provider()) is ZenexProvider)
sys.exit(1 if fails else 0)
