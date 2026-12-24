import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from providers import CompositeProvider, Country, Provider, ProviderError, Service  # noqa: E402
fails = []
def check(n, c, e=""):
    print(("PASS " if c else "FAIL ") + n, "" if c else f"-> {e}")
    if not c: fails.append(n)
class P(Provider):
    def __init__(self, n): self.n, self.down = n, False
    def services(self):
        if self.down: raise ProviderError("down")
        return [Service("whatsapp", "WHATSAPP", self.n)]
    def countries(self, s):
        if self.down: raise ProviderError("down")
        return [Country("ID", "INDONESIA", self.n)]
a, b = P(1500), P(52000)
c = CompositeProvider([a, b])
check("normal: stok digabung", c.services()[0].stock == 53500, c.services())
b.down = True
check("provider gagal: pakai daftar terakhir, stok tidak hilang", c.services()[0].stock == 53500, c.services())
check("negara juga memakai daftar terakhir", c.countries("whatsapp")[0].stock == 1500, c.countries("whatsapp"))
c2 = CompositeProvider([P(1500), P(52000)]); c2.providers[1].down = True
check("belum pernah berhasil: hanya provider yang hidup", c2.services()[0].stock == 1500, c2.services())
c3 = CompositeProvider([P(1), P(2)]); c3.providers[0].down = c3.providers[1].down = True
try: c3.services(); ok = False
except ProviderError: ok = True
check("semua gagal: error diteruskan", ok)
c.CATALOG_STALE = -1
check("cache kedaluwarsa tidak dipakai", c.services()[0].stock == 1500, c.services())
sys.exit(1 if fails else 0)
