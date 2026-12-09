"""Page « Invité » sur l'ESP32 — port de rpi_server/guest.py (mêmes règles, sans Flask).

Une page du synoptique nommée « Invité » / « Invités » / « Guest » (accents, casse et décorations ignorés) est diffusée
seule sur un second port (port web + 1 par défaut). Liste blanche automatique : seules les variables des widgets
commandables de cette page sont écrivables (consigne bornée à son min/max) ; ni navigation, ni démarrage/arrêt du PLC.
Config facultative : config.json "guest": {"enabled": true, "port": 81}. Pas de login propre : réseau local de confiance.
"""
import json
import os
import time

import store_mp as S
import server_mp as H

GUEST_NAMES = ("invite", "invites", "guest", "guests")
BOOL_TYPES = ("relay", "toggle", "dv_push", "dv_toggle", "push_3d", "toggle_btn_3d", "toggle_3d", "btn_3d", "switch_m")
NUM_TYPES = ("setpoint", "sp_card", "numentry", "numeric")
BTN_ACTIONS = ("set_dv", "reset_dv", "pulse_dv", "set_mem", "reset_mem")
NAV_TYPES = ("nav_page", "nav_back")
STATE_SCALARS = ("running", "cycle", "ts", "on_rpi")
STATE_DICTS = ("gpio", "memory", "analog", "registers", "av_vars", "dv_vars", "timers", "counters", "pids")
_ACC = {"à": "a", "â": "a", "ä": "a", "á": "a", "é": "e", "è": "e", "ê": "e", "ë": "e", "î": "i", "ï": "i", "í": "i",
        "ô": "o", "ö": "o", "ó": "o", "ù": "u", "û": "u", "ü": "u", "ú": "u", "ç": "c", "ÿ": "y", "ñ": "n", "œ": "oe", "æ": "ae"}
_OPS = "<>=+*/()&|!"


def _norm(s):
    out, last_space = [], True
    for ch in str(s or "").lower():
        ch = _ACC.get(ch, ch)
        if ("a" <= ch <= "z") or ("0" <= ch <= "9"):
            out.append(ch)
            last_space = False
        elif not last_space:
            out.append(" ")
            last_space = True
    return "".join(out).strip()


def is_guest_name(name):
    return _norm(name) in GUEST_NAMES


def find_guest_page(syn):
    if isinstance(syn, dict):
        for p in syn.get("pages") or []:
            if isinstance(p, dict) and is_guest_name(p.get("name")):
                return p
    return None


def _words(s):
    out, cur = [], ""
    for ch in s:
        if ch.isalpha() or ch.isdigit() or ch in "_.":
            cur += ch
        else:
            if cur:
                out.append(cur)
            cur = ""
    if cur:
        out.append(cur)
    return out


def _strings(o, out):
    if isinstance(o, str):
        out.add(o)
        if any(c in o for c in _OPS):
            out.update(_words(o))
    elif isinstance(o, dict):
        for v in o.values():
            _strings(v, out)
    elif isinstance(o, list):
        for v in o:
            _strings(v, out)


def _fnum(v):
    try:
        f = float(v)
        return f if f == f and abs(f) != float("inf") else None
    except (TypeError, ValueError):
        return None


def _is_m(ref):
    return len(ref) > 1 and ref[0] == "M" and ref[1:].isdigit()


class Policy:
    def __init__(self, page):
        self.widgets = [w for w in (page.get("widgets") or []) if isinstance(w, dict) and w.get("type") not in NAV_TYPES]
        self.page = dict(page)
        self.page["widgets"] = self.widgets
        self.page["isPopup"] = False
        strs = set()
        _strings(self.widgets, strs)
        self.read_refs = {s.lower() for s in strs if s}
        self.bool_refs, self.num_refs, self.pins = set(), {}, set()
        for w in self.widgets:
            t, ref = w.get("type"), str(w.get("varRef") or "").strip()
            if not ref:
                continue
            if t == "relay" and ref.isdigit():
                self.pins.add(int(ref))
            elif t in BOOL_TYPES or (t == "button" and w.get("action") in BTN_ACTIONS):
                self.bool_refs.add(ref.lower())
            elif t in NUM_TYPES:
                self.num_refs[ref.lower()] = (_fnum(w.get("min")), _fnum(w.get("max")))
        self.blob = json.dumps(self.page)

    def can_dv(self, ref):
        return ref.lower() in self.bool_refs and not _is_m(ref)

    def can_mem(self, ref):
        return _is_m(ref) and ref.lower() in self.bool_refs

    def can_reg(self, ref):
        return ref.startswith("RF") and ref.lower() in self.num_refs

    def can_av(self, ref):
        return ref.lower() in self.num_refs and not ref.startswith("RF") and not _is_m(ref)

    def clamp(self, ref, val):
        lo, hi = self.num_refs.get(ref.lower(), (None, None))
        if lo is not None and val < lo:
            val = lo
        if hi is not None and val > hi:
            val = hi
        return val

    def filter_state(self, s):
        refs = self.read_refs
        out = {k: s[k] for k in STATE_SCALARS if k in s}
        out["error"] = True if s.get("error") else None          # pas de détail interne
        for k in STATE_DICTS:
            d = s.get(k) or {}
            if k == "analog":
                out[k] = {n: v for n, v in d.items() if str(n).lower() in refs or str((v or {}).get("name", "")).lower() in refs}
            else:
                out[k] = {n: v for n, v in d.items() if str(n).lower() in refs}
        return out


class Guest:
    HDR = [("Cache-Control", "no-store"), ("X-Frame-Options", "DENY"), ("X-Content-Type-Options", "nosniff")]

    def __init__(self, web, srv):
        self.web, self.srv = web, srv
        self._pol, self._sig = None, None
        self.hits = {}

    def policy(self):
        try:
            st = os.stat("synoptic.json")
        except OSError:
            self._pol = self._sig = None
            return None
        sig = (st[8], st[6])
        if sig != self._sig:
            self._sig = sig
            page = find_guest_page(S.jload("synoptic.json", None))
            self._pol = Policy(page) if page else None
        return self._pol

    def images(self):
        syn = S.jload("synoptic.json", {}) or {}
        pol = self._pol
        return [im for im in (syn.get("images") or []) if isinstance(im, dict) and str(im.get("id", "")) and str(im["id"]) in pol.blob]

    def _write(self, path, key, check, d, ip, numeric=False):
        pol = self._pol
        now = time.time()
        q = [t for t in self.hits.get(ip, []) if now - t < 10]
        self.hits[ip] = q
        if len(q) >= 30:
            return ("j", 429, {"ok": False, "error": "trop de commandes"}, self.HDR)
        q.append(now)
        if not isinstance(d, dict):
            return ("j", 400, {"ok": False, "error": "requête invalide"}, self.HDR)
        ref = str(d.get(key, "")).strip()
        if not check(pol, ref):
            print("[GUEST] commande refusée", path, ref, ip)
            return ("j", 403, {"ok": False, "error": "commande non autorisée"}, self.HDR)
        if numeric:
            v = _fnum(d.get("value"))
            if v is None:
                return ("j", 400, {"ok": False, "error": "valeur invalide"}, self.HDR)
            d = dict(d)
            d["value"] = pol.clamp(ref, v)
        code, out = self.srv.dispatch("POST", path, {}, d)
        return ("j", code, out, self.HDR)

    def handle_req(self, method, path, q, raw, ip):
        pol = self.policy()
        if pol is None:
            return ("b", 404, "Page invité indisponible", "text/plain; charset=utf-8", self.HDR)
        if method == "GET":
            if path == "/":
                n = "guest_m1.html" if q.get("mobile") == "1" else "guest.html"
                for p in ("web/" + n + ".gz", "web/" + n):
                    if S.exists(p):
                        return ("f", 200, p, "text/html; charset=utf-8", self.HDR)
                return ("b", 404, "Page invité non déployée", "text/plain; charset=utf-8", self.HDR)
            if path == "/static/synoptic_canvas.js":
                for p in ("web/synoptic_canvas.js.gz", "web/synoptic_canvas.js"):
                    if S.exists(p):
                        return ("f", 200, p, "application/javascript", self.HDR)
            if path == "/api/synoptic":
                return ("j", 200, {"pages": [pol.page], "curPage": 0, "showNavBar": False, "images": self.images()}, self.HDR)
            if path == "/api/state":
                return ("j", 200, pol.filter_state(self.web.snapshot()), self.HDR)
            if path == "/api/gpio/config":
                out = {}
                for pin, c in self.web.e.gpio.items():
                    if str(pin) in pol.read_refs:
                        out[str(pin)] = {"name": c.get("name", "GPIO%s" % pin), "mode": c.get("mode", "output")}
                return ("j", 200, out, self.HDR)
            if path.startswith("/api/history/"):
                ref = H.unquote(path[13:])
                if ref.lower() in pol.read_refs:
                    return ("j", 200, [{"ts": t, "v": v} for t, v in self.web.hist.get(ref, int(float(q.get("hours", 24))))], self.HDR)
        elif method == "POST":
            try:
                d = json.loads(raw) if raw else None
            except ValueError:
                d = None
            if path == "/api/dv/write":
                return self._write(path, "varname", lambda p, r: p.can_dv(r), d, ip)
            if path == "/api/memory/write":
                return self._write(path, "ref", lambda p, r: p.can_mem(r), d, ip)
            if path == "/api/av/write":
                return self._write(path, "varname", lambda p, r: p.can_av(r), d, ip, True)
            if path == "/api/register/write":
                return self._write(path, "ref", lambda p, r: p.can_reg(r), d, ip, True)
            if path == "/api/gpio/write":
                return self._write(path, "pin", lambda p, r: r.isdigit() and int(r) in p.pins, d, ip)
        return ("b", 404, "Page invité indisponible", "text/plain; charset=utf-8", self.HDR)

    async def handle(self, reader, writer):
        try:
            head = await H.read_head(reader)
            if head is None:
                return
            method, path, q, hdr = head
            n = int(hdr.get("content-length", "0") or 0)
            raw = await H.read_body(reader, min(n, 65536)) if n else b""
            await H.http_send(writer, self.handle_req(method, path, q, raw, H.peer(writer)), cors=False)
        except Exception as ex:
            try:
                await H.http_send(writer, ("j", 500, {"error": str(ex)}), cors=False)
            except Exception:
                pass
        finally:
            await H.close(writer)

    async def serve(self, port):
        await H.serve_http(self.handle, "0.0.0.0", port)
