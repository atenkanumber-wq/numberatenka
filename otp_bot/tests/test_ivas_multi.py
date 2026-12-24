"""Dua akun iVAS: stok dijumlahkan, nomor diambil dari kedua akun, OTP dibaca dari akun pemilik nomor, key terpisah."""
import json, os, sys, threading, time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
os.environ.update(PROVIDER="mock", DB_PATH=":memory:")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import config  # noqa: E402
from ivas import IvasProvider  # noqa: E402
from providers import CompositeProvider, ProviderError, make_provider  # noqa: E402
fails = []
def check(n, c, e=""):
    print(("PASS " if c else "FAIL ") + n, "" if c else f"-> {e}")
    if not c: fails.append(n)
ACC = {"sk_A": {"numbers": [f"6288345{i:05d}" for i in range(3)], "msgs": [], "calls": 0},
       "sk_B": {"numbers": [f"4915112{i:05d}" for i in range(4)], "msgs": [], "calls": 0}}
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        key = (self.headers.get("Authorization") or "").replace("Bearer ", "")
        a = ACC.get(key); u = urlparse(self.path)
        def send(code, body):
            raw = json.dumps(body).encode(); self.send_response(code); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
        if not a: return send(401, {"success": False, "error": {"code": "UNAUTHORIZED", "message": "bad key"}})
        a["calls"] += 1
        if u.path.endswith("/numbers"):
            rows = [{"number": n, "range_name": ("INDONESIA 1" if n.startswith("62") else "GERMANY 1"), "a2p_rate": 0.01} for n in a["numbers"]]
            return send(200, {"success": True, "data": rows, "pagination": {"current_page": 1, "per_page": 100, "total": len(rows)}})
        if u.path.endswith("/messages"): return send(200, {"success": True, "data": a["msgs"]})
        send(404, {"success": False})
srv = ThreadingHTTPServer(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
config.IVAS_API_BASE = f"http://127.0.0.1:{srv.server_address[1]}/api/v1"
config.IVAS_MIN_GAP = 0; config.IVAS_POLL_MIN = 0; config.IVAS_REUSE_COOLDOWN = 900
config.PROVIDER, config.IVAS_API_KEY, config.IVAS_API_KEYS = "ivas", "sk_A", ["sk_A", "sk_B"]
p = make_provider()
check("2 key → 2 provider iVAS (akun 1 & 2) digabung", isinstance(p, CompositeProvider) and [x.ref_prefix for x in p.providers] == ["iv:", "iw:"], getattr(p, "providers", p))
svc = {s.code: s for s in p.services()}
check("stok DIJUMLAHKAN dari kedua akun (3 + 4)", svc["whatsapp"].stock == 7, svc)
ids = {c.code: c.stock for c in p.countries("whatsapp")}
check("negara per akun: ID 3 dari akun 1, DE 4 dari akun 2", ids == {"ID": 3, "DE": 4}, ids)
ni = p.acquire("whatsapp", "ID", 2); nd = p.acquire("whatsapp", "DE", 2)
check("ref nomor ID berawalan iv:, nomor DE berawalan iw:", all(n.ref.startswith("iv:") for n in ni) and all(n.ref.startswith("iw:") for n in nd), (ni, nd))
t = datetime.now(timezone.utc).isoformat(timespec="seconds")
ACC["sk_A"]["msgs"] = [{"source": "WhatsApp", "range_name": "INDONESIA 1", "number": ni[0].number.lstrip("+"), "message": "Kode WhatsApp 111-111", "received_at": t}]
ACC["sk_B"]["msgs"] = [{"source": "WhatsApp", "range_name": "GERMANY 1", "number": nd[0].number.lstrip("+"), "message": "Kode WhatsApp 222-222", "received_at": t}]
time.sleep(0.2)
got = p.poll([ni[0].ref, nd[0].ref])
check("OTP tiap nomor dibaca dari akun pemiliknya", str(got.get(ni[0].ref)) == "111111" and str(got.get(nd[0].ref)) == "222222", got)
check("tiap akun memakai key sendiri (tidak ada 401)", ACC["sk_A"]["calls"] > 0 and ACC["sk_B"]["calls"] > 0 and all(not x.stats.errs for x in p.providers))
d = p.diag()
check("diag menampilkan akun 1 dan akun 2", any("iVAS akun 1" in x for x in d) and any("iVAS akun 2" in x for x in d), d)
ACC["sk_B"]["numbers"] = []
# satu akun kosong tidak merusak akun lain
p.providers[1].refresh_numbers()
check("akun 2 kosong → negara DE hilang, akun 1 tetap jalan", {c.code for c in p.countries("whatsapp")} == {"ID"})
config.IVAS_API_KEYS = ["sk_A"]
check("1 key → satu IvasProvider biasa (prefix iv:)", type(make_provider()) is IvasProvider)
sys.exit(1 if fails else 0)
