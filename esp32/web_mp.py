"""Couche web de l'ESP32 : pages SCADA / synoptique, connexion, historique, recettes, sauvegardes, calibration, rapports,
configuration Telegram — mêmes URL et mêmes réponses JSON que le serveur RPi (les pages du RPi fonctionnent telles quelles).

Pages : servies depuis web/*.gz (copiées au déploiement). Synoptique : synoptic.json. Historique : RAM (store_mp.History).
Sans bibliothèque externe (hashlib / os.urandom intégrés à MicroPython).
"""
import json
import os
import time

import store_mp as S

LOGIN_HTML = """<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Connexion — PLC ESP32</title><style>body{background:#0d1117;color:#e6edf3;font-family:system-ui,sans-serif;display:flex;
align-items:center;justify-content:center;height:100vh;margin:0}form{background:#161b22;border:1px solid #30363d;border-radius:10px;
padding:28px;width:290px}h1{font-size:18px;margin:0 0 16px}input{width:100%;box-sizing:border-box;margin:6px 0;padding:9px;
background:#0d1117;color:#e6edf3;border:1px solid #30363d;border-radius:6px}button{width:100%;margin-top:10px;padding:10px;
background:#238636;color:#fff;border:0;border-radius:6px;font-size:15px;cursor:pointer}#e{color:#f85149;font-size:13px;min-height:18px}
</style></head><body><form onsubmit="return go()"><h1>🔐 PLC ESP32</h1><input id="u" placeholder="Utilisateur" autocomplete="username">
<input id="p" type="password" placeholder="Mot de passe" autocomplete="current-password"><div id="e"></div><button>Se connecter</button></form>
<script>function go(){fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:
document.getElementById('u').value,password:document.getElementById('p').value})}).then(function(r){return r.json()}).then(function(d){
if(d.ok){location.href='/'}else{document.getElementById('e').textContent=d.error||'Refusé'}}).catch(function(){
document.getElementById('e').textContent='Carte injoignable'});return false}</script></body></html>"""

CTYPES = {"html": "text/html; charset=utf-8", "js": "application/javascript", "json": "application/json", "css": "text/css",
          "png": "image/png", "svg": "image/svg+xml", "ico": "image/x-icon", "csv": "text/csv"}


def J(obj, code=200, headers=None):
    return ("j", code, obj, headers)


def ctype_of(name):
    return CTYPES.get(name.rsplit(".", 1)[-1].lower(), "application/octet-stream")


def hex_(b):
    return "".join("%02x" % c for c in b)


def hash_pw(salt, pwd, rounds=1000):
    import hashlib
    d = (salt + pwd).encode()
    for _ in range(rounds):
        d = hashlib.sha256(d + salt.encode()).digest()
    return hex_(d)


def same(a, b):
    if len(a) != len(b):
        return False
    r = 0
    for x, y in zip(a, b):
        r |= ord(x) ^ ord(y)
    return r == 0


class Auth:
    """Connexion par cookie de session. config.json : "auth": {"enabled", "username", "salt", "password_sha256",
    "open_reads" (vrai par défaut : /api/state & co restent lisibles sans connexion, pour le moniteur du studio)}."""
    COOKIE = "plcsid"

    def __init__(self, cfg):
        self.load(cfg)
        self.sessions = {}
        self.fails = {}

    def load(self, cfg):
        a = (cfg or {}).get("auth") or {}
        self.enabled = bool(a.get("enabled")) and bool(a.get("password_sha256"))
        self.user = a.get("username", "admin")
        self.salt = a.get("salt", "")
        self.hash = a.get("password_sha256", "")
        self.open_reads = bool(a.get("open_reads", True))
        self.ttl = int(a.get("session_hours", 24)) * 3600

    @staticmethod
    def make(username, password, enabled=True, open_reads=True):
        salt = hex_(os.urandom(8))
        return {"enabled": enabled, "username": username, "salt": salt, "password_sha256": hash_pw(salt, password),
                "open_reads": open_reads}

    def _cookie(self, hdr):
        for part in hdr.get("cookie", "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == self.COOKIE:
                return v
        return ""

    def check(self, hdr):
        if not self.enabled:
            return False
        t = self._cookie(hdr)
        exp = self.sessions.get(t)
        if exp and exp > time.time():
            return True
        if exp:
            self.sessions.pop(t, None)
        return False

    def login(self, user, pwd, ip):
        now = time.time()
        f = [t for t in self.fails.get(ip, []) if now - t < 300]
        self.fails[ip] = f
        if len(f) >= 5:
            return None, "trop de tentatives, réessayer dans quelques minutes"
        if same(str(user), self.user) and same(hash_pw(self.salt, str(pwd)), self.hash):
            tok = hex_(os.urandom(16))
            if len(self.sessions) > 20:
                for k in [k for k, v in self.sessions.items() if v < now]:
                    self.sessions.pop(k, None)
                if len(self.sessions) > 20:
                    self.sessions.pop(next(iter(self.sessions)))
            self.sessions[tok] = now + self.ttl
            self.fails.pop(ip, None)
            return tok, None
        f.append(now)
        return None, "identifiants incorrects"


def _fnum(x, default=0):
    try:
        return int(float(x))
    except (TypeError, ValueError):
        return default


class Web:
    def __init__(self, engine, hal, cfg, token=None, history=None):
        self.e = engine
        self.hal = hal
        self.cfg = cfg or {}
        self.token = token
        self.auth = Auth(cfg)
        self.cal = S.Calibration()
        self.rec = S.Recipes()
        self.bak = S.Backups(keep=int((cfg or {}).get("backup_keep", 10)))
        hc = (cfg or {}).get("history") or {}
        self.hist = history or S.History(points=hc.get("points", 720), period_s=hc.get("period_s", 30))
        self.tg = None                    # tg_mp.Bot
        self.srv = None
        self.refresh_history_refs()

    # ── utilitaires ──────────────────────────────────────────────────────────
    def cfg_update(self, section, data):
        c = S.jload("config.json", {}) or {}
        c[section] = data
        S.jsave("config.json", c)
        self.cfg[section] = data

    def refresh_history_refs(self):
        """Suivre les variables des widgets « courbe » du synoptique."""
        try:
            syn = S.jload("synoptic.json", None)
        except Exception:
            return
        if not isinstance(syn, dict):
            return
        pages = syn.get("pages") or [syn]
        for pg in pages:
            for w in (pg.get("widgets") or []):
                t = str(w.get("type", "")).lower()
                if ("hist" in t or "curve" in t or "trend" in t) and w.get("varRef"):
                    self.hist.track(str(w["varRef"]))

    def on_program(self, program):
        self.bak.auto_save_on_deploy(program)

    def snapshot(self):
        s = self.e.snapshot()
        self.cal.apply_snapshot(s)
        s["on_rpi"] = False
        return s

    # ── pages et fichiers (réponses non JSON, cookies) ───────────────────────
    def _page(self, name):
        p = "web/" + name
        if S.exists(p + ".gz"):
            return ("f", 200, p + ".gz", "text/html; charset=utf-8", [("Cache-Control", "no-cache")])
        if S.exists(p):
            return ("f", 200, p, "text/html; charset=utf-8", [("Cache-Control", "no-cache")])
        return ("b", 404, "<h3>Pages web non déployées</h3><p>Redéployer avec « Interface web » cochée.</p>",
                "text/html; charset=utf-8", None)

    def special(self, method, path, q, hdr, raw, ip):
        a = self.auth
        authed = (not a.enabled) or a.check(hdr) or (bool(self.token) and hdr.get("authorization", "") == "Bearer " + self.token)
        if method == "GET":
            if path in ("/", "/scada", "/synoptic", "/index.html"):
                if not authed:
                    return ("r", 302, "/login", None)
                if path == "/scada":
                    return self._page("scada.html")
                if path == "/synoptic":
                    return self._page("synoptic_m1.html" if q.get("mobile") == "1" else "synoptic.html")
                return self._page("index.html")
            if path == "/login":
                return ("b", 200, LOGIN_HTML, "text/html; charset=utf-8", None) if a.enabled else ("r", 302, "/", None)
            if path == "/manifest.json":
                return self._static("manifest.json", "application/manifest+json")
            if path == "/sw.js":
                return self._static("sw.js", "application/javascript", [("Service-Worker-Allowed", "/"), ("Cache-Control", "no-cache")])
            if path.startswith("/static/"):
                return self._static(path[8:])
            if path == "/api/synoptic":
                if S.exists("synoptic.json"):
                    return ("f", 200, "synoptic.json", "application/json", None)
                return J({"widgets": [], "background": "#0d1117", "grid": 20})
            if path == "/api/analog/history/csv":
                ch, h = q.get("channel", "ANA0"), _fnum(q.get("hours"), 24)
                rows = ["timestamp,datetime,celsius"] + ["%d,%s,%.2f" % (t, self._fmt(t), v) for t, v in self.hist.get(ch, h)]
                return self._csv(rows, "%s_%dh.csv" % (ch, h))
            if path.startswith("/api/history/") and path.endswith("/csv"):
                from server_mp import unquote
                ref, h = unquote(path[13:-4]), _fnum(q.get("hours"), 24)
                self.hist.track(ref)
                rows = ["timestamp,datetime,ref,value"] + ["%d,%s,%s,%s" % (t, self._fmt(t), ref, v) for t, v in self.hist.get(ref, h)]
                return self._csv(rows, "%s_%dh.csv" % (ref, h))
            if path == "/api/report/html":
                return ("b", 200, self.report_html(_fnum(q.get("hours"), 24)), "text/html; charset=utf-8", None)
            if path == "/api/report/csv":
                return self._csv(self.report_csv(_fnum(q.get("hours"), 24)), "rapport_%dh.csv" % _fnum(q.get("hours"), 24))
            if path.startswith("/api/backup/download/"):
                p = self.bak.get_path(path[len("/api/backup/download/"):])
                if not p or not authed:
                    return J({"error": "introuvable"}, 404)
                return ("f", 200, p, "application/json", [("Content-Disposition", "attachment; filename=%s" % p.rsplit("/", 1)[-1])])
        elif method == "POST":
            if path == "/api/login":
                try:
                    d = json.loads(raw) if raw else {}
                except ValueError:
                    d = {}
                if not a.enabled:
                    return J({"ok": True, "auth": False})
                tok, err = a.login(d.get("username", ""), d.get("password", ""), ip)
                if tok:
                    return J({"ok": True}, 200, [("Set-Cookie", "%s=%s; Path=/; HttpOnly; SameSite=Lax; Max-Age=%d" % (a.COOKIE, tok, a.ttl))])
                return J({"ok": False, "error": err}, 429 if "tentatives" in (err or "") else 401)
            if path in ("/api/logout", "/logout"):
                a.sessions.pop(a._cookie(hdr), None)
                return J({"ok": True}, 200, [("Set-Cookie", "%s=; Path=/; Max-Age=0" % a.COOKIE)])
            if path == "/api/synoptic":
                try:
                    json.loads(raw)
                except ValueError:
                    return J({"ok": False, "error": "JSON invalide"}, 400)
                with open("synoptic.json.tmp", "wb") as f:
                    f.write(raw)
                try:
                    os.remove("synoptic.json")
                except OSError:
                    pass
                os.rename("synoptic.json.tmp", "synoptic.json")
                self.refresh_history_refs()
                return J({"ok": True})
        return None

    def _static(self, name, ctype=None, headers=None):
        if ".." in name or "/" in name:
            return J({"error": "interdit"}, 403)
        for p in ("web/" + name + ".gz", "web/" + name):
            if S.exists(p):
                return ("f", 200, p, ctype or ctype_of(name), headers or [("Cache-Control", "max-age=86400")])
        return J({"error": "inconnu"}, 404)

    @staticmethod
    def _csv(rows, fname):
        return ("b", 200, "\n".join(rows) + "\n", "text/csv; charset=utf-8",
                [("Content-Disposition", "attachment; filename=" + fname)])

    @staticmethod
    def _fmt(ts):
        t = ts - (946684800 if time.gmtime(0)[0] == 2000 else 0)
        import datetime as _dt
        off = _dt._offset(t) if hasattr(_dt, "_offset") else 0
        g = time.gmtime(t + off)
        return "%04d-%02d-%02d %02d:%02d:%02d" % g[:6]

    # ── API JSON ─────────────────────────────────────────────────────────────
    def json_api(self, method, path, q, d):
        e = self.e
        d = d if isinstance(d, dict) else {}
        if method == "GET":
            return self._get(path, q)
        if path == "/api/memory/write":
            ref = str(d.get("ref", ""))
            if ref.startswith("M"):
                e.memory[ref] = bool(d.get("value", False))
                return 200, {"ok": True, "ref": ref, "value": e.memory[ref]}
            return 400, {"error": "Ref invalide"}
        if path == "/api/set_register":
            ref = str(d.get("id", ""))
            try:
                v = float(d.get("value", 0))
                if ref.startswith("RF"):
                    e.write_register(ref, v)
                else:
                    e.write_av(ref, v)
                return 200, {"ok": True}
            except Exception as ex:
                return 200, {"ok": False, "error": str(ex)}
        if path == "/api/set_dv":
            try:
                e.write_dv(str(d.get("id", "")), bool(int(d.get("value", 0))))
                return 200, {"ok": True}
            except Exception as ex:
                return 200, {"ok": False, "error": str(ex)}
        if path == "/api/action":
            act, ref = d.get("action", ""), d.get("ref", "")
            if act == "plc_start":
                if not e._running:
                    e.start()
                return 200, {"ok": True, "action": "started"}
            if act == "plc_stop":
                e.stop()
                return 200, {"ok": True, "action": "stopped"}
            if act == "reset":
                if ref:
                    e.write_dv(ref, False)
                return 200, {"ok": True}
            return 200, {"ok": False, "error": "Action inconnue: %s" % act}
        if path == "/api/dv/reset":
            keys = list(e.snapshot()["dv_vars"].keys())
            for k in keys:
                e.write_dv(k, False)
            return 200, {"ok": True, "reset": keys}
        if path == "/api/gpio/force_clear":
            e._gpio_force.clear()
            e._dv_force.clear()
            return 200, {"ok": True, "msg": "Tous les forçages libérés"}
        if path == "/api/recipes/save":
            return 200, {"ok": self.rec.save_recipe(d.get("name", ""), d.get("description", ""), d.get("setpoints", {}), d.get("memory", {}))}
        if path == "/api/recipes/apply":
            return 200, {"ok": self.rec.apply(d.get("name", ""), e)}
        if path == "/api/recipes/delete":
            return 200, {"ok": self.rec.delete_recipe(d.get("name", ""))}
        if path == "/api/recipes/snapshot":
            return 200, {"ok": self.rec.snapshot_from_engine(e, d.get("name", ""), d.get("description", ""))}
        if path == "/api/backup/save":
            info = self.bak.save(e.program, d.get("label", ""))
            return 200, {"ok": bool(info), "backup": info}
        if path == "/api/backup/restore":
            bid = d.get("id", "")
            prog = self.bak.restore(bid)
            if prog is None:
                return 404, {"ok": False, "error": "Sauvegarde introuvable"}
            if e.program:
                self.bak.save(e.program, "Avant restauration → %s" % bid)
            e.load_program(prog)
            S.jsave("program.json", prog)
            return 200, {"ok": True, "blocks": len(prog)}
        if path == "/api/backup/delete":
            return 200, {"ok": self.bak.delete(d.get("id", ""))}
        if path == "/api/calibration/reset":
            ch = d.get("channel", "")
            if ch:
                self.cal.set(ch, {"offset": 0.0, "gain": 1.0})
                return 200, {"ok": True}
            return 200, {"ok": False}
        if path.startswith("/api/calibration/"):
            return 200, {"ok": self.cal.set(path[len("/api/calibration/"):], d)}
        if path == "/api/telegram/config":
            return self._tg_config_set(d)
        if path == "/api/telegram/test":
            if not self.tg:
                return 200, {"ok": False, "error": "Telegram indisponible"}
            return 200, self.tg.test()
        if path == "/api/telegram/start":
            if self.tg:
                self.tg.restart(self.cfg.get("telegram", {}))
            return 200, {"ok": bool(self.tg), "running": bool(self.tg and self.tg.running)}
        if path == "/api/auth/config":
            return self._auth_config_set(d)
        return None

    def _get(self, path, q):
        e = self.e
        if path == "/api/state":
            return 200, self.snapshot()
        if path == "/api/analog/latest":
            now = S.now_unix()
            return 200, {k: {"celsius": v.get("celsius"), "ts": now} for k, v in e.analog.items() if isinstance(v, dict)}
        if path == "/api/analog/history":
            return 200, [{"ts": t, "t": round(v, 2)} for t, v in self.hist.get(q.get("channel", "ANA0"), _fnum(q.get("hours"), 24))]
        if path == "/api/analog/stats":
            ch, h = q.get("channel", "ANA0"), _fnum(q.get("hours"), 24)
            vals = [v for _t, v in self.hist.get(ch, h)]
            if not vals:
                return 200, {"channel": ch, "count": 0}
            return 200, {"channel": ch, "hours": h, "count": len(vals), "min": round(min(vals), 2), "max": round(max(vals), 2),
                         "avg": round(sum(vals) / len(vals), 2), "last": round(vals[-1], 2)}
        if path.startswith("/api/history/") and not path.endswith("/csv"):
            from server_mp import unquote
            ref = unquote(path[13:])
            self.hist.track(ref)
            return 200, [{"ts": t, "v": v} for t, v in self.hist.get(ref, _fnum(q.get("hours"), 24))]
        if path == "/api/gpio/config":
            return 200, {str(p): {"name": c.get("name", "GPIO%s" % p), "mode": c.get("mode", "output")} for p, c in e.gpio.items()}
        if path == "/api/gpio/status":
            out = {}
            for p, c in e.gpio.items():
                pin = self.hal.pins.get(int(p)) if self.hal else None
                out[str(p)] = {"name": c.get("name", ""), "mode": c.get("mode", ""), "logic": c.get("value"),
                               "physical": ("HIGH" if pin.value() else "LOW") if pin else "sim", "pull": c.get("pull", "off")}
            return 200, out
        if path == "/api/gpio/forces":
            return 200, {"gpio_forced": {str(k): v for k, v in e._gpio_force.items()}, "dv_forced": dict(e._dv_force)}
        if path == "/api/recipes":
            return 200, self.rec.get_all()
        if path == "/api/backup/list":
            return 200, self.bak.list_backups()
        if path == "/api/calibration":
            return 200, self.cal.get_all()
        if path == "/api/report/json":
            h = _fnum(q.get("hours"), 24)
            out = {}
            for ch in sorted(e.analog, key=lambda x: int(x[3:]) if x[3:].isdigit() else 0):
                c = self.cal.get(ch)
                out[ch] = {"name": c.get("name") or ch, "current": e.analog[ch].get("celsius"), "alarm_high": c["alarm_high"],
                           "alarm_low": c["alarm_low"], "history": [{"ts": t, "t": round(v, 2)} for t, v in self.hist.get(ch, h)]}
            return 200, out
        if path == "/api/telegram/config":
            c = self.cfg.get("telegram", {})
            return 200, {"enabled": c.get("enabled", False), "has_token": bool(c.get("token")), "chat_ids": c.get("chat_ids", []),
                         "alarm_high": c.get("alarm_high", 85.0), "alarm_low": c.get("alarm_low", 3.0),
                         "report_hour": c.get("report_hour", 8), "report_enabled": c.get("report_enabled", True),
                         "alarmes_tor": c.get("alarmes_tor", []), "bot_running": bool(self.tg and self.tg.running)}
        if path == "/api/auth/status":
            return 200, {"enabled": self.auth.enabled, "username": self.auth.user, "open_reads": self.auth.open_reads, "https": False}
        return None

    def _tg_config_set(self, d):
        c = dict(self.cfg.get("telegram", {}))
        for k in ("enabled", "chat_ids", "alarm_high", "alarm_low", "report_hour", "report_enabled", "notify_relays", "notify_plc",
                  "alarm_cooldown_s", "relay_cooldown_s", "alarmes_tor"):
            if k in d:
                c[k] = d[k]
        if d.get("token"):
            c["token"] = d["token"]
        self.cfg_update("telegram", c)
        if self.tg:
            self.tg.restart(c)
        return 200, {"ok": True, "enabled": c.get("enabled", False), "running": bool(self.tg and self.tg.running)}

    def _auth_config_set(self, d):
        a = dict(self.cfg.get("auth") or {})
        if "enabled" in d:
            a["enabled"] = bool(d["enabled"])
        if "open_reads" in d:
            a["open_reads"] = bool(d["open_reads"])
        if d.get("username"):
            a["username"] = str(d["username"])
        if d.get("password"):
            n = Auth.make(a.get("username", "admin"), str(d["password"]))
            a["salt"], a["password_sha256"] = n["salt"], n["password_sha256"]
        if a.get("enabled") and not a.get("password_sha256"):
            return 400, {"ok": False, "error": "mot de passe requis pour activer la connexion"}
        self.cfg_update("auth", a)
        self.auth.load(self.cfg)
        return 200, {"ok": True, "enabled": self.auth.enabled}

    # ── rapports ─────────────────────────────────────────────────────────────
    def _spark(self, pts, hi, lo, w=120, h=30):
        if len(pts) < 2:
            return ""
        step = max(1, len(pts) // 60)
        v = [p[1] for p in pts][::step]
        mn, mx = min(v), max(v)
        span = (mx - mn) or 1.0
        pl = " ".join("%.1f,%.1f" % (i * w / (len(v) - 1), h - 2 - (x - mn) / span * (h - 4)) for i, x in enumerate(v))
        col = "#f85149" if mx > hi else ("#58a6ff" if mn < lo else "#3fb950")
        return '<svg width="%d" height="%d"><polyline fill="none" stroke="%s" stroke-width="1.5" points="%s"/></svg>' % (w, h, col, pl)

    def report_html(self, hours):
        e = self.e
        rows = []
        for ch in sorted(e.analog, key=lambda x: int(x[3:]) if x[3:].isdigit() else 0):
            cur = e.analog[ch].get("celsius")
            if cur is None or cur != cur:
                continue
            c = self.cal.get(ch)
            cur = self.cal.apply(ch, cur)
            pts = self.hist.get(ch, hours)
            vals = [self.cal.apply(ch, p[1]) for p in pts] or [cur]
            st = "🔴 haute" if cur > c["alarm_high"] else ("🔵 basse" if cur < c["alarm_low"] else "🟢 ok")
            rows.append("<tr><td>%s</td><td>%s</td><td><b>%.1f °C</b></td><td>%.1f</td><td>%.1f</td><td>%.1f</td><td>%s</td><td>%s</td></tr>" % (
                ch, c["name"], cur, min(vals), max(vals), sum(vals) / len(vals), st, self._spark(pts, c["alarm_high"], c["alarm_low"])))
        s = e.snapshot()
        return ("<!DOCTYPE html><html lang='fr'><head><meta charset='utf-8'><title>Rapport PLC ESP32</title><style>body{font-family:system-ui;"
                "background:#fff;color:#111;margin:24px}table{border-collapse:collapse}td,th{border:1px solid #ccc;padding:5px 9px;text-align:left}"
                "th{background:#eee}</style></head><body><h1>Rapport PLC ESP32 — %d h</h1><p>%s · PLC %s · %s cycles · erreur : %s</p>"
                "<table><tr><th>Canal</th><th>Nom</th><th>Actuel</th><th>Min</th><th>Max</th><th>Moy</th><th>État</th><th>Courbe</th></tr>%s</table>"
                "<p style='color:#777;font-size:12px'>Historique conservé en mémoire (perdu au redémarrage de la carte).</p></body></html>") % (
            hours, S.local_iso().replace("T", " "), "RUN" if s["running"] else "STOP", s["cycle"], s["error"] or "aucune", "".join(rows))

    def report_csv(self, hours):
        rows = ["timestamp,datetime,channel,name,celsius"]
        for ch in sorted(self.e.analog, key=lambda x: int(x[3:]) if x[3:].isdigit() else 0):
            nm = self.cal.get_name(ch)
            for t, v in self.hist.get(ch, hours):
                rows.append("%d,%s,%s,%s,%.2f" % (t, self._fmt(t), ch, nm, self.cal.apply(ch, v)))
        return rows
