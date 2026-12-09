"""Bot Telegram de l'ESP32 (MicroPython, asyncio) — port compact de rpi_server/telegram_bot.py.

Fonctions : messages d'alarme (sondes, entrées TOR configurées), blocs TELEGRAM (message / retour à la normale / rappel),
blocs TELEGRAM_BTN (/boutons, /<cmd> [on|off], boutons tactiles), commandes /status /temp /relais /on /off /consigne /recette
/rapport /notifs /plcstart /plcstop, notifications de relais et d'état du PLC, rapport quotidien.
HTTPS direct vers api.telegram.org (asyncio.open_connection ssl=True) ; cfg "api_base" pour un serveur de test.
Les messages sont mis en file (jamais bloquant pour le scan) ; interrogation longue (getUpdates) dans une tâche à part.
"""
import json
import time
try:
    import asyncio
except ImportError:
    import uasyncio as asyncio

import datetime as _dt

HELP_TEXT = """🤖 *Commandes PLC ESP32*
📊 /status — État du PLC · /temp — Températures · /relais — Relais (boutons ON/OFF)
/on K1 · /off K1 — Commander un relais
▶ /plcstart · ■ /plcstop — Démarrer / arrêter le scan (confirmation)
📊 /rapport — Rapport immédiat
🔔 /notifs — État des notifications · /notifs relais on|off
🎯 /consigne — Voir les consignes · /consigne ambiance 20
📋 /recette — Lister / appliquer une recette
🔘 /boutons — Boutons « Bouton Telegram » du studio · /nom [on|off]
ℹ️ /menu ou /aide — cette aide"""


def log_exc(msg, ex):
    print(msg, ex)
    try:
        import sys
        sys.print_exception(ex)
    except Exception:
        pass


def md_esc(t):
    t = str(t)
    for ch in ("_", "*", "`", "["):
        t = t.replace(ch, "\\" + ch)
    return t


def slug(text):
    out = ""
    for ch in str(text or "").strip().lower():
        out += ch if (("a" <= ch <= "z") or ("0" <= ch <= "9") or ch == "_") else "_"
    while "__" in out:
        out = out.replace("__", "_")
    return out.strip("_")[:32]


def now_s(fmt="%d/%m/%Y %H:%M:%S"):
    return _dt.datetime.now().strftime(fmt)


def truthy(v):
    try:
        return float(v) != 0.0
    except (TypeError, ValueError):
        return bool(v)


def resolve_ref(snap, ref):
    if ref is None or isinstance(ref, bool):
        return None
    r = str(ref).strip()
    u = r.upper()
    pin = None
    if r.isdigit():
        pin = r
    elif u.startswith("GPIO") and u[4:].isdigit():
        pin = u[4:]
    if pin is not None:
        g = (snap.get("gpio") or {}).get(pin)
        if g is None:
            g = (snap.get("gpio") or {}).get(int(pin))
        return g.get("value") if isinstance(g, dict) else None
    if u.startswith("RF") and u[2:].isdigit():
        return (snap.get("registers") or {}).get(u)
    if u.startswith("M") and u[1:].isdigit():
        return (snap.get("memory") or {}).get(u)
    for table in ("dv_vars", "av_vars"):
        t = snap.get(table) or {}
        if r in t:
            return t[r]
        if r.lower() in t:
            return t[r.lower()]
    return None


def format_message(tpl, snap):
    """{RF247}, {RF247:.1f}, {M7}, {nom_variable}, {date}, {heure} → valeurs."""
    out, s, i = "", str(tpl), 0
    while i < len(s):
        j = s.find("{", i)
        if j < 0:
            out += s[i:]
            break
        k = s.find("}", j)
        n = s.find("{", j + 1)
        if k < 0 or (0 <= n < k):
            out += s[i:j + 1]
            i = j + 1
            continue
        out += s[i:j]
        ref, _, spec = s[j + 1:k].partition(":")
        ref = ref.strip()
        low = ref.lower()
        if low == "date":
            out += now_s("%d/%m/%Y")
        elif low == "heure":
            out += now_s("%H:%M:%S")
        else:
            v = resolve_ref(snap, ref)
            if v is None:
                out += "?"
            elif isinstance(v, bool):
                out += "1" if v else "0"
            else:
                try:
                    f = float(v)
                    out += ("{:" + spec + "}").format(f) if spec else (str(int(f)) if f == int(f) else "%.1f" % f)
                except (TypeError, ValueError):
                    out += str(v)
        i = k + 1
    return out


class Bot:
    def __init__(self, engine, cfg, web=None, srv=None):
        self.e, self.web, self.srv = engine, web, srv
        self._q = []
        self._tasks = False
        self.configure(cfg)

    # ── configuration ────────────────────────────────────────────────────────
    def configure(self, cfg):
        c = cfg or {}
        self.cfg = c
        self.enabled = bool(c.get("enabled", False))
        self.token = c.get("token", "")
        self.chat_ids = [str(x) for x in c.get("chat_ids", [])]
        self.alarm_high = float(c.get("alarm_high", 90.0))
        self.alarm_low = float(c.get("alarm_low", 2.0))
        self.report_hour = int(c.get("report_hour", 8))
        self.report_enabled = bool(c.get("report_enabled", True))
        self.notify_relays = bool(c.get("notify_relays", False))
        self.notify_plc = bool(c.get("notify_plc", True))
        self.alarm_cooldown = int(c.get("alarm_cooldown_s", 600))
        self.relay_cooldown = int(c.get("relay_cooldown_s", 30))
        self.api_base = c.get("api_base", "https://api.telegram.org")
        self._offset, self._skipped = 0, False
        self._last_alarm, self._last_relay, self._prev_gpio = {}, {}, {}
        self._prev_running, self._last_report_day = None, None
        self._tor_state, self._tor_warned = {}, set()
        self._tor_defs = self._parse_tor(c.get("alarmes_tor", []))
        self._recipes = []

    def restart(self, cfg):
        self.configure(cfg)

    @property
    def running(self):
        return self.enabled and bool(self.token) and self._tasks

    @staticmethod
    def _parse_tor(raw):
        out = []
        if not isinstance(raw, list):
            return out
        for i, d in enumerate(raw):
            if not isinstance(d, dict) or d.get("source") in (None, ""):
                continue
            try:
                out.append({"key": "%d:%s" % (i, d.get("source")), "name": str(d.get("name") or d.get("source")),
                            "source": d.get("source"), "active": bool(d.get("active", True)),
                            "delay_s": max(0.0, float(d.get("delay_s", 3))), "repeat_s": max(0.0, float(d.get("repeat_s", 0))),
                            "notify_clear": bool(d.get("notify_clear", True)),
                            "info": [x for x in (d.get("info") or []) if isinstance(x, dict) and x.get("ref")]})
            except (TypeError, ValueError):
                pass
        return out

    # ── envoi (file d'attente) ───────────────────────────────────────────────
    def _enqueue(self, method, payload):
        if len(self._q) >= 30:
            self._q.pop(0)
        self._q.append((method, payload, 0))

    def send(self, text, chat_id=None, parse_mode="Markdown", reply_markup=None):
        if not self.enabled or not self.token:
            return
        for cid in ([chat_id] if chat_id else self.chat_ids):
            p = {"chat_id": cid, "text": text, "parse_mode": parse_mode, "disable_web_page_preview": True}
            if reply_markup is not None:
                p["reply_markup"] = reply_markup
            self._enqueue("sendMessage", p)

    def test(self):
        if not self.enabled or not self.token:
            return {"ok": False, "error": "Telegram désactivé ou jeton absent"}
        if not self.chat_ids:
            return {"ok": False, "error": "aucun chat_id : envoyer /start au bot, il répondra avec votre ID à saisir"}
        self.send("✅ *Test PLC ESP32* — le bot fonctionne.\n_%s_" % now_s())
        return {"ok": True, "queued": len(self._q)}

    async def _call(self, method, payload, timeout=15):
        scheme, _, rest = self.api_base.partition("://")
        hostport = rest.split("/")[0]
        host, _, port = hostport.partition(":")
        port = int(port) if port else (443 if scheme == "https" else 80)
        body = json.dumps(payload).encode()
        req = ("POST /bot%s/%s HTTP/1.0\r\nHost: %s\r\nContent-Type: application/json\r\nContent-Length: %d\r\n"
               "Connection: close\r\n\r\n" % (self.token, method, host, len(body))).encode() + body
        r, w = await asyncio.wait_for(asyncio.open_connection(host, port, ssl=(scheme == "https")), timeout)
        try:
            w.write(req)
            await w.drain()
            data = b""
            while True:
                chunk = await asyncio.wait_for(r.read(512), timeout)
                if not chunk:
                    break
                data += chunk
        finally:
            try:
                w.close()
                await w.wait_closed()
            except Exception:
                pass
        i = data.find(b"\r\n\r\n")
        return json.loads(data[i + 4:]) if i >= 0 else {}

    async def _sender(self):
        while True:
            if not self._q or not self.enabled or not self.token:
                await asyncio.sleep(0.3)
                continue
            method, p, tries = self._q.pop(0)
            try:
                r = await self._call(method, p)
                if not r.get("ok") and method == "sendMessage" and p.get("parse_mode"):
                    err = str(r.get("description", "")).lower()
                    if "parse" in err or "entity" in err:
                        p = dict(p)
                        p.pop("parse_mode", None)
                        p["text"] = p["text"].replace("*", "").replace("`", "").replace("\\", "")
                        await self._call(method, p)
            except Exception as ex:
                if tries < 1:
                    self._q.insert(0, (method, p, tries + 1))
                print("[TG] envoi :", ex)
                await asyncio.sleep(2)
            await asyncio.sleep(0.05)

    async def _poller(self):
        while True:
            if not self.enabled or not self.token:
                self._skipped = False
                await asyncio.sleep(3)
                continue
            try:
                if not self._skipped:
                    try:
                        await self._call("deleteWebhook", {})
                    except Exception:
                        pass
                    r = await self._call("getUpdates", {"offset": -1, "timeout": 0})
                    for u in r.get("result", []):
                        self._offset = u["update_id"] + 1
                    self._skipped = True
                    continue
                r = await self._call("getUpdates", {"offset": self._offset, "timeout": 10,
                                                    "allowed_updates": ["message", "callback_query"]}, timeout=25)
                for u in r.get("result", []):
                    self._offset = u["update_id"] + 1
                    try:
                        if "message" in u:
                            self._handle(u["message"])
                        elif "callback_query" in u:
                            self._callback(u["callback_query"])
                    except Exception as ex:
                        log_exc("[TG] commande :", ex)
            except Exception as ex:
                print("[TG] interrogation :", ex)
                await asyncio.sleep(5)

    async def run(self):
        self._tasks = True
        asyncio.create_task(self._sender())
        await self._poller()

    # ── alarmes (appelées à chaque scan) ─────────────────────────────────────
    def _thresholds(self, ana):
        if self.web is not None:
            try:
                hi, lo = self.web.cal.get_alarms(ana)
                return float(hi), float(lo)
            except Exception:
                pass
        return self.alarm_high, self.alarm_low

    def check_alarms(self, analog):
        if not self.enabled or not self.chat_ids:
            return
        now = time.time()
        names = {}
        for b in list(self.e.program or []):
            if str(b.get("type", "")).lower() == "sensor":
                ref, nm = b.get("ref", ""), b.get("name", "")
                if ref and nm:
                    names[ref] = nm.replace("_", " ")
        for ana, info in analog.items():
            t = info.get("celsius")
            if t is None or t != t or (names and ana not in names) or t < -60 or t > 150:
                continue
            if self.web is not None:
                t = self.web.cal.apply(ana, t)
            nm = names.get(ana) or info.get("name", ana)
            hi, lo = self._thresholds(ana)
            khi, klo = ana + "_hi", ana + "_lo"
            if t > hi:
                if now - self._last_alarm.get(khi, 0) > self.alarm_cooldown:
                    self._last_alarm[khi] = now
                    self.send("🔴 *ALARME HAUTE — %s*\nTempérature : *%.1f°C* (seuil %s°C)\n_%s_" % (md_esc(nm), t, hi, now_s()))
            elif t < lo:
                if now - self._last_alarm.get(klo, 0) > self.alarm_cooldown:
                    self._last_alarm[klo] = now
                    self.send("🔵 *ALARME GEL — %s*\nTempérature : *%.1f°C* (seuil %s°C)\n_%s_" % (md_esc(nm), t, lo, now_s()))
            else:
                self._last_alarm.pop(khi, None)
                self._last_alarm.pop(klo, None)

    def _tor_step(self, key, in_alarm, delay_s, repeat_s, now):
        st = self._tor_state.setdefault(key, {"raw": False, "since": now, "confirmed": False, "t_start": 0.0, "last_sent": 0.0})
        if in_alarm != st["raw"]:
            st["raw"], st["since"] = in_alarm, now
        stable = (now - st["since"]) >= delay_s
        if stable and in_alarm and not st["confirmed"]:
            st["confirmed"], st["t_start"], st["last_sent"] = True, now, now
            return "alarm"
        if stable and not in_alarm and st["confirmed"]:
            st["confirmed"] = False
            return "clear"
        if st["confirmed"] and repeat_s > 0 and now - st["last_sent"] >= repeat_s:
            st["last_sent"] = now
            return "repeat"
        return None

    @staticmethod
    def _dur(sec):
        sec = int(sec)
        if sec < 60:
            return "%d s" % sec
        if sec < 3600:
            return "%d min %02d s" % (sec // 60, sec % 60)
        return "%d h %02d min" % (sec // 3600, (sec % 3600) // 60)

    def check_digital_alarms(self, snap):
        if not self.enabled or not self.chat_ids or not self._tor_defs:
            return
        now = time.time()
        for d in self._tor_defs:
            v = resolve_ref(snap, d["source"])
            if v is None:
                continue
            ev = self._tor_step(d["key"], truthy(v) == d["active"], d["delay_s"], d["repeat_s"], now)
            if ev is None:
                continue
            st = self._tor_state[d["key"]]
            info = ""
            for x in d["info"]:
                iv = resolve_ref(snap, x["ref"])
                info += "\n• %s : %s" % (md_esc(x.get("label") or x["ref"]), "?" if iv is None else ("%.1f" % float(iv) if not isinstance(iv, bool) else int(iv)))
            if ev == "alarm":
                self.send("🚨 *%s*\n_%s_%s" % (md_esc(d["name"]), now_s(), info))
            elif ev == "clear" and d["notify_clear"]:
                self.send("✅ *%s* — retour à la normale\n_%s · durée %s_" % (md_esc(d["name"]), now_s("%H:%M:%S"), self._dur(now - st["t_start"])))
            elif ev == "repeat":
                self.send("🚨 *%s* — toujours en défaut depuis %s%s" % (md_esc(d["name"]), self._dur(now - st["t_start"]), info))

    def check_blocks(self, snap):
        """Blocs TELEGRAM du programme : message à l'activation (après delay_s), retour à la normale, rappel."""
        if not self.enabled or not self.chat_ids:
            return
        now = time.time()
        for b in list(self.e.program or []):
            if str(b.get("type", "")).lower() != "telegram":
                continue
            try:
                trig = bool(self.e.eval_cond(b.get("condition"), default_if_none=False))
                if b.get("invert"):
                    trig = not trig
                ev = self._tor_step("blk:" + str(b.get("id", "")), trig, max(0.0, float(b.get("delay_s", 3))),
                                    max(0.0, float(b.get("repeat_s", 0))), now)
                if ev is None:
                    continue
                text = b.get("msg", "") if ev in ("alarm", "repeat") else b.get("msg_clear", "")
                if str(text or "").strip():
                    self.send(format_message(text, snap))
            except (TypeError, ValueError):
                pass

    def check_relay_changes(self, gpio):
        if not self.enabled or not self.chat_ids or not self.notify_relays:
            return
        now = time.time()
        for p, c in gpio.items():
            if c.get("mode") != "output":
                continue
            pin, val = str(p), bool(c.get("value", False))
            prev = self._prev_gpio.get(pin)
            if prev is None:
                self._prev_gpio[pin] = val
                continue
            if val != prev:
                self._prev_gpio[pin] = val
                if now - self._last_relay.get(pin, 0) < self.relay_cooldown:
                    continue
                self._last_relay[pin] = now
                self.send("%s %s %s\n_%s_" % ("🟢" if val else "⚫", md_esc(c.get("name", "GPIO" + pin)),
                                                "activé" if val else "désactivé", now_s("%H:%M:%S")))

    def check_plc_state(self, running):
        if not self.enabled or not self.chat_ids or not self.notify_plc:
            return
        if self._prev_running is None:
            self._prev_running = running
            return
        if running != self._prev_running:
            self._prev_running = running
            self.send("%s\n_%s_" % ("▶ *PLC démarré*" if running else "■ *PLC arrêté*", now_s()))

    def check_daily_report(self):
        if not self.report_enabled or not self.enabled or not self.chat_ids:
            return
        d = _dt.datetime.now()
        day = (d.year, d.month, d.day)
        if d.hour == self.report_hour and self._last_report_day != day:
            self._last_report_day = day
            self._report()

    def on_scan(self, snap):
        """Appelé par Services à chaque scan."""
        self.check_alarms(snap.get("analog", {}))
        self.check_digital_alarms(snap)
        self.check_blocks(snap)
        self.check_relay_changes(snap.get("gpio", {}))
        self.check_plc_state(snap.get("running", False))
        self.check_daily_report()

    # ── commandes ────────────────────────────────────────────────────────────
    def _snap(self):
        return self.web.snapshot() if self.web else self.e.snapshot()

    def _report(self, chat_id=None):
        s = self._snap()
        lines = ["📊 *Rapport %s*\n" % now_s("%d/%m/%Y %H:%M"), "🌡 *Températures :*"]
        for aid in sorted(s.get("analog", {}), key=lambda x: int(x[3:]) if x[3:].isdigit() else 99):
            info = s["analog"][aid]
            t = info.get("celsius")
            if t is not None and t == t:
                hi, lo = self._thresholds(aid)
                lines.append("  %s %s : *%.1f°C*" % ("🔴" if t > hi else "🔵" if t < lo else "🟢", md_esc(info.get("name", aid)), t))
        act = [c.get("name", "GPIO%s" % p) for p, c in s.get("gpio", {}).items() if c.get("mode") == "output" and c.get("value")]
        lines.append("\n⚡ *Relais actifs :* " + (", ".join(md_esc(n) for n in act) if act else "tous OFF"))
        cons = {k: v for k, v in s.get("registers", {}).items() if k.startswith("RF") and k[2:].isdigit() and int(k[2:]) <= 15}
        if cons:
            lines.append("\n🎯 *Consignes :*")
            for k in sorted(cons, key=lambda x: int(x[2:])):
                lines.append("  *%s* = %.1f" % (k, cons[k]))
        lines.append("\n⚙️ PLC : %s | cycles : %s | erreur : %s" % ("▶ RUN" if s.get("running") else "■ STOP", s.get("cycle", 0),
                                                                    md_esc(s.get("error") or "—")))
        self.send("\n".join(lines), chat_id)

    def buttons(self):
        out, seen = [], set()
        for b in list(self.e.program or []):
            if not isinstance(b, dict) or str(b.get("type", "")).lower() != "telegram_btn":
                continue
            bid, target = str(b.get("id", "")).strip(), str(b.get("target", "") or "").strip()
            if not bid or not target or bid in seen:
                continue
            seen.add(bid)
            label = str(b.get("label") or "").strip() or target
            out.append({"bid": bid, "label": label[:40], "target": target, "cmd": slug(b.get("cmd") or label) or slug(target)})
        return out

    def _btn_write(self, target, state):
        t = str(target).strip()
        if t.upper().startswith("RF") and t[2:].isdigit():
            self.e.write_register(t.upper(), 1.0 if state else 0.0)
        elif t.isdigit():
            self.e.write_dv(int(t), bool(state))
        else:
            self.e.write_dv(t, bool(state))

    def _btn_view(self, buttons, override=None):
        override = override or {}
        snap = self._snap()
        lines, rows = [], []
        for b in buttons:
            on = override.get(b["bid"])
            if on is None:
                on = truthy(resolve_ref(snap, b["target"]))
            lines.append("%s — %s" % ("🟢 *ON*" if on else "⚫ off", md_esc(b["label"])))
            rows.append([{"text": "🟢 %s ON" % b["label"], "callback_data": "tgb:%s:on" % b["bid"]},
                         {"text": "⚫ %s OFF" % b["label"], "callback_data": "tgb:%s:off" % b["bid"]}])
        return ("🔘 *Commandes :*\n\n" if len(buttons) > 1 else "") + "\n".join(lines), {"inline_keyboard": rows}

    def _relay_pin(self, name):
        n = str(name).strip().upper()
        for p, c in self.e.gpio.items():
            if c.get("mode") != "output":
                continue
            nm = str(c.get("name", "")).upper()
            if n == str(p) or n == nm or (nm.split() and nm.split()[0] == n):
                return int(p), c.get("name", "GPIO%s" % p)
        return None, None

    def _relay_write(self, pin, state):
        if self.srv:
            self.srv.dispatch("POST", "/api/gpio/write", {}, {"pin": pin, "value": 1 if state else 0})
        else:
            self.e.write_signal(pin, state)

    @staticmethod
    def _parse_cmd(text):
        parts = text.strip().split()
        if not parts:
            return "", []
        raw = parts[0].lstrip("/").lower()
        raw = raw.split("@")[0].replace("\\_", "_").replace("\\", "")
        return raw, parts[1:]

    def _handle(self, msg):
        chat_id = str((msg.get("chat") or {}).get("id", ""))
        text = (msg.get("text") or "").strip()
        if not text or not chat_id:
            return
        if self.chat_ids and chat_id not in self.chat_ids:
            self.send("⛔ Accès non autorisé.\nVotre ID : `%s`" % chat_id, chat_id)
            return
        if not self.chat_ids:
            self.send("ℹ️ Aucun chat_id configuré.\nVotre ID : `%s` — à saisir dans la configuration Telegram." % chat_id, chat_id)
            return
        cmd, args = self._parse_cmd(text)
        if not cmd:
            return
        e, snap = self.e, None
        if cmd in ("aide", "help", "menu", "start"):
            cmds = [b["cmd"] for b in self.buttons() if b["cmd"]]
            self.send(HELP_TEXT + (("\n\n🔘 Boutons : " + ", ".join("/" + md_esc(c) for c in cmds)) if cmds else ""), chat_id)
        elif cmd == "ping":
            self.send("🏓 Pong !\n_%s_" % now_s("%H:%M:%S"), chat_id)
        elif cmd == "status":
            s = e.snapshot()
            ok = sum(1 for v in s.get("analog", {}).values() if v.get("celsius") is not None)
            on = sum(1 for c in s.get("gpio", {}).values() if c.get("mode") == "output" and c.get("value"))
            self.send("⚙️ *État PLC ESP32*\nPLC : %s\nSondes actives : *%d*\nRelais actifs : *%d*\nCycles : *%s*\nDernière erreur : %s\n_%s_" % (
                "▶ *RUN*" if s.get("running") else "■ *STOP*", ok, on, s.get("cycle", 0),
                "`%s`" % md_esc(s["error"]) if s.get("error") else "aucune", now_s()), chat_id)
        elif cmd in ("temp", "temperatures", "t"):
            s = self._snap()
            lines = ["🌡 *Températures :*"]
            for aid in sorted(s.get("analog", {}), key=lambda x: int(x[3:]) if x[3:].isdigit() else 99):
                info = s["analog"][aid]
                t = info.get("celsius")
                if t is not None and t == t:
                    lines.append("  %s : *%.1f°C*" % (md_esc(info.get("name", aid)), t))
            self.send("\n".join(lines) if len(lines) > 1 else "🌡 Aucune sonde active.", chat_id)
        elif cmd in ("relais", "relay", "r"):
            lines, rows = ["⚡ *Relais :*"], []
            for p, c in sorted(e.gpio.items(), key=lambda kv: int(kv[0])):
                if c.get("mode") != "output":
                    continue
                nm = c.get("name", "GPIO%s" % p)
                lines.append("%s %s" % ("🟢" if c.get("value") else "⚫", md_esc(nm)))
                rows.append([{"text": "🟢 %s" % nm[:18], "callback_data": "rl:%s:on" % p}, {"text": "⚫ %s" % nm[:18], "callback_data": "rl:%s:off" % p}])
            self.send("\n".join(lines), chat_id, reply_markup={"inline_keyboard": rows[:20]} if rows else None)
        elif cmd in ("on", "off"):
            if not args:
                self.send("❓ Préciser le relais — ex: `/%s K1`" % cmd, chat_id)
            else:
                pin, nm = self._relay_pin(args[0])
                if pin is None:
                    self.send("❓ Relais inconnu : `%s`" % md_esc(args[0]), chat_id)
                else:
                    self._relay_write(pin, cmd == "on")
                    self.send("%s %s %s" % ("🟢" if cmd == "on" else "⚫", md_esc(nm), "activé" if cmd == "on" else "désactivé"), chat_id)
        elif cmd == "plcstart":
            self.send("⚠️ Confirmer le démarrage du scan PLC ?\nRépondre `/plcstart_confirm`.", chat_id)
        elif cmd == "plcstart_confirm":
            e.start()
            self.send("▶ PLC *démarré*.", chat_id)
        elif cmd in ("plcstop", "stop"):
            self.send("⚠️ Confirmer l'arrêt du scan PLC ?\nRépondre `/plcstop_confirm`.", chat_id)
        elif cmd == "plcstop_confirm":
            e.stop()
            self.send("■ PLC *arrêté*.", chat_id)
        elif cmd in ("boutons", "btn", "commandes"):
            bs = self.buttons()
            if not bs:
                self.send("🔘 Aucun bouton défini.\nAjouter un bloc *Bouton Telegram* dans le studio, puis redéployer.", chat_id)
            else:
                text, kb = self._btn_view(bs)
                self.send(text, chat_id, reply_markup=kb)
        elif cmd == "notifs":
            if len(args) == 2 and args[0] == "relais":
                self.cfg["notify_relays"] = self.notify_relays = args[1] == "on"
                if self.web:
                    self.web.cfg_update("telegram", self.cfg)
            self.send("🔔 *Notifications*\nRelais : %s\nÉtat PLC : %s\nRapport quotidien : %s (%d h)" % (
                "on" if self.notify_relays else "off", "on" if self.notify_plc else "off",
                "on" if self.report_enabled else "off", self.report_hour), chat_id)
        elif cmd == "consigne":
            self._consigne(chat_id, args)
        elif cmd == "recette":
            self._recette(chat_id, args)
        elif cmd == "rapport":
            self._report(chat_id)
        else:
            match = [b for b in self.buttons() if b["cmd"] and b["cmd"] == cmd]
            if match:
                b = match[0]
                a = args[0].lower() if args else ""
                if a in ("on", "1", "off", "0"):
                    st = a in ("on", "1")
                    self._btn_write(b["target"], st)
                    self.send("🔘 %s %s" % (md_esc(b["label"]), "🟢 activé" if st else "⚫ désactivé"), chat_id)
                else:
                    text, kb = self._btn_view([b])
                    self.send(text, chat_id, reply_markup=kb)
                return
            av = {k: v for k, v in e.snapshot().get("av_vars", {}).items() if not k.startswith("_") and isinstance(v, (int, float)) and not isinstance(v, bool)}
            cands = [cmd] if cmd in av else [k for k in av if cmd in k]
            if len(cands) == 1:
                if args:
                    self._consigne(chat_id, [cands[0], args[0]])
                else:
                    self.send("🎯 *%s* = *%.2f*\n_Pour modifier : `/%s 20.5`_" % (md_esc(cands[0]), av[cands[0]], cands[0]), chat_id)
            else:
                self.send("❓ Commande inconnue : `/%s`\nTaper /menu." % md_esc(cmd), chat_id)

    def _consigne(self, chat_id, args):
        e = self.e
        s = e.snapshot()
        if not args:
            lines = ["🎯 *Consignes :*"]
            for k in sorted((k for k in s["registers"] if k.startswith("RF") and k[2:].isdigit() and int(k[2:]) <= 15), key=lambda x: int(x[2:])):
                lines.append("  *%s* = %.1f" % (k, s["registers"][k]))
            for k, v in sorted(s["av_vars"].items()):
                if not k.startswith("_") and isinstance(v, (int, float)) and not isinstance(v, bool):
                    lines.append("  *%s* = %.2f" % (md_esc(k), v))
            self.send("\n".join(lines), chat_id)
            return
        if len(args) < 2:
            self.send("❓ `/consigne nom valeur` — ex: `/consigne ambiance 20`", chat_id)
            return
        try:
            val = float(args[1].replace(",", "."))
        except ValueError:
            self.send("❓ Valeur invalide : `%s`" % md_esc(args[1]), chat_id)
            return
        name = args[0]
        if name.upper().startswith("RF") and name[2:].isdigit():
            e.write_register(name.upper(), val)
            self.send("🎯 *%s* = *%.2f*" % (name.upper(), val), chat_id)
            return
        av = [k for k in s["av_vars"] if not k.startswith("_") and (k == name.lower() or name.lower() in k)]
        if len(av) == 1:
            e.write_av(av[0], val)
            self.send("🎯 *%s* = *%.2f*" % (md_esc(av[0]), val), chat_id)
        else:
            self.send("❓ Consigne introuvable ou ambiguë : `%s`" % md_esc(name), chat_id)

    def _recette(self, chat_id, args):
        if self.web is None:
            return
        names = sorted(self.web.rec.get_all())
        if not args:
            self._recipes = names
            if not names:
                self.send("📋 Aucune recette enregistrée.", chat_id)
                return
            rows = [[{"text": "▶ %s" % n[:30], "callback_data": "rc:%d" % i}] for i, n in enumerate(names[:20])]
            self.send("📋 *Recettes :*\n" + "\n".join("• " + md_esc(n) for n in names), chat_id, reply_markup={"inline_keyboard": rows})
            return
        name = " ".join(args)
        ok = self.web.rec.apply(name, self.e)
        self.send("📋 Recette *%s* %s" % (md_esc(name), "appliquée ✅" if ok else "introuvable ❌"), chat_id)

    def _callback(self, cq):
        chat_id = str(((cq.get("message") or {}).get("chat") or {}).get("id", ""))
        data = cq.get("data", "")
        cid = cq.get("id")
        if self.chat_ids and chat_id not in self.chat_ids:
            self._enqueue("answerCallbackQuery", {"callback_query_id": cid, "text": "⛔ Non autorisé", "show_alert": True})
            return
        def ans(t, alert=False):
            self._enqueue("answerCallbackQuery", {"callback_query_id": cid, "text": t, "show_alert": alert})
        parts = data.split(":")
        if parts[0] == "tgb" and len(parts) == 3:
            bs = self.buttons()
            b = None
            for x in bs:
                if x["bid"] == parts[1]:
                    b = x
                    break
            if b is None:
                ans("❓ Bouton expiré — relance /boutons", True)
                return
            st = parts[2] == "on"
            self._btn_write(b["target"], st)
            ans("%s %s" % (b["label"], "ON" if st else "OFF"))
            msg = cq.get("message") or {}
            rows = (msg.get("reply_markup") or {}).get("inline_keyboard") or []
            text, kb = self._btn_view([b] if len(rows) == 1 else bs, {parts[1]: st})
            if msg.get("message_id"):
                self._enqueue("editMessageText", {"chat_id": chat_id, "message_id": msg["message_id"], "text": text,
                                                  "parse_mode": "Markdown", "reply_markup": kb})
        elif parts[0] == "rl" and len(parts) == 3 and parts[1].isdigit():
            self._relay_write(int(parts[1]), parts[2] == "on")
            ans("Relais %s %s" % (parts[1], parts[2].upper()))
        elif parts[0] == "rc" and len(parts) == 2 and parts[1].isdigit() and int(parts[1]) < len(self._recipes) and self.web:
            ok = self.web.rec.apply(self._recipes[int(parts[1])], self.e)
            ans("Recette %s" % ("appliquée" if ok else "introuvable"))
        else:
            ans("❓ Action inconnue")
