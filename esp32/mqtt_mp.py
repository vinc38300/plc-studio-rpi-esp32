"""Pont MQTT de l'ESP32 (MicroPython, asyncio) — port de rpi_server/mqtt_bridge.py, client MQTT 3.1.1 intégré (sans umqtt).

Blocs « mqtt » du programme : reg_out = registre alimenté par le topic (abonnement, val_type, stale_timeout), reg_in = registre
publié sur le topic (retain). Keepalive Venus OS (R/<portal>/keepalive) et watchdog de valeur figée comme sur le RPi.
config.json : "mqtt": {"enabled": true, "host": "192.168.1.10", "port": 1883, "username": "", "password": "",
                       "keepalive": 60, "portal_id": "", "keepalive_refresh": 45}
Messages publiés/reçus en QoS 0 (les PUBLISH reçus en QoS 1 sont acquittés).
"""
import json
import time
try:
    import asyncio
except ImportError:
    import uasyncio as asyncio


def _rl(n):
    out = bytearray()
    while True:
        b = n % 128
        n //= 128
        out.append(b | 128 if n else b)
        if not n:
            return bytes(out)


def _s(x):
    b = x.encode() if isinstance(x, str) else bytes(x)
    return len(b).to_bytes(2, "big") + b


def to_float(payload, default=0.0):
    try:
        s = payload.decode().strip()
    except Exception:
        return default
    low = s.lower()
    if low in ("true", "on", "1"):
        return 1.0
    if low in ("false", "off", "0"):
        return 0.0
    try:
        return float(s)
    except ValueError:
        pass
    try:
        d = json.loads(s)
        if isinstance(d, dict):
            for k in ("value", "v", "val", "power", "W", "watt"):
                if k in d:
                    return float(d[k])
            return float(list(d.values())[0])
        return float(d)
    except Exception:
        return default


class MQTT:
    def __init__(self, engine, cfg):
        self.e = engine
        c = cfg or {}
        self.cfg = c
        self.enabled = bool(c.get("enabled", False))
        self.subs, self.pubs = {}, {}          # topic -> [{reg_out, stale}] ; reg -> {topic, retain}
        self.prev, self.last_seen, self.last_raw, self.frozen = {}, {}, {}, {}
        self.portal = c.get("portal_id") or None
        self.connected = False
        self._out = []                         # paquets à émettre
        self._resub = False
        self._pid = 1

    def configure_blocks(self, program):
        self.subs, self.pubs = {}, {}
        self.prev, self.last_seen, self.last_raw, self.frozen = {}, {}, {}, {}
        for b in program or []:
            if str(b.get("type", "")).lower() != "mqtt" or not b.get("topic"):
                continue
            topic, ro, ri = b["topic"], b.get("reg_out", ""), b.get("reg_in", "")
            try:
                stale = float(b.get("stale_timeout") or 0)
            except (TypeError, ValueError):
                stale = 0
            if ro:
                self.subs.setdefault(topic, []).append({"reg_out": ro, "stale": stale if stale > 0 else None})
                if stale > 0:
                    self.last_seen.setdefault(ro, time.time())
            if ri:
                self.pubs[ri] = {"topic": topic, "retain": bool(b.get("retain", False))}
        if not self.cfg.get("portal_id"):
            for t in self.subs:
                p = t.split("/")
                if len(p) > 2 and p[0] in ("N", "W") and len(p[1]) >= 6:
                    self.portal = p[1]
                    break
        self._resub = True

    def on_scan(self, snap):
        """Publie les registres « reg_in » qui ont changé (appelé à chaque scan)."""
        if not self.connected:
            return
        regs = snap.get("registers", {})
        for reg, info in self.pubs.items():
            v = regs.get(reg)
            if v is None:
                continue
            v = float(v)
            p = self.prev.get(reg)
            if p is not None and abs(p - v) < 1e-6:
                continue
            self.prev[reg] = v
            payload = ("1" if v else "0") if abs(v) < 0.5 else str(round(v, 3))
            self._publish(info["topic"], payload, info["retain"])

    def _publish(self, topic, payload, retain=False):
        if len(self._out) < 60:
            self._out.append(bytes([0x30 | (1 if retain else 0)]) + _rl(2 + len(topic.encode()) + len(payload)) + _s(topic) + payload.encode())

    # ── tâche principale ─────────────────────────────────────────────────────
    async def run(self):
        while True:
            if not self.enabled:
                await asyncio.sleep(5)
                continue
            try:
                await self._session()
            except Exception as ex:
                print("[MQTT] erreur :", ex)
            self.connected = False
            await asyncio.sleep(15)

    async def _read_packet(self, r, timeout):
        b = await asyncio.wait_for(r.readexactly(1), timeout)
        n, mult = 0, 1
        while True:
            c = (await asyncio.wait_for(r.readexactly(1), 5))[0]
            n += (c & 127) * mult
            if not c & 128:
                break
            mult *= 128
        body = await asyncio.wait_for(r.readexactly(n), 10) if n else b""
        return b[0], body

    async def _session(self):
        c = self.cfg
        host, port, ka = c.get("host", "localhost"), int(c.get("port", 1883)), int(c.get("keepalive", 60))
        r, w = await asyncio.wait_for(asyncio.open_connection(host, port), 10)
        try:
            user, pwd = c.get("username", ""), c.get("password", "")
            flags = 0x02 | (0x80 if user else 0) | (0x40 if user and pwd else 0)
            cid = "esp32-plc-%d" % (time.time() % 100000)
            vh = _s("MQTT") + bytes([4, flags]) + ka.to_bytes(2, "big")
            pl = _s(cid) + (_s(user) if user else b"") + (_s(pwd) if user and pwd else b"")
            w.write(bytes([0x10]) + _rl(len(vh) + len(pl)) + vh + pl)
            await w.drain()
            t, body = await self._read_packet(r, 10)
            if t != 0x20 or len(body) < 2 or body[1] != 0:
                raise OSError("connexion refusée")
            self.connected = True
            self._resub = True
            now = time.time()
            last_ping, last_ka, last_wd = now, 0, now
            while True:
                if self._resub:
                    self._resub = False
                    for t_ in self.subs:
                        self._pid = self._pid % 65000 + 1
                        pk = self._pid.to_bytes(2, "big") + _s(t_) + b"\x00"
                        w.write(bytes([0x82]) + _rl(len(pk)) + pk)
                    await w.drain()
                while self._out:
                    w.write(self._out.pop(0))
                await w.drain()
                now = time.time()
                if now - last_ping >= ka / 2:
                    w.write(b"\xc0\x00")
                    last_ping = now
                if self.portal and now - last_ka >= int(c.get("keepalive_refresh", 45)):
                    last_ka = now
                    self._publish("R/%s/keepalive" % self.portal, "")
                if now - last_wd >= 2:
                    last_wd = now
                    self._watchdog(now)
                try:
                    t, body = await self._read_packet(r, 0.5)
                except asyncio.TimeoutError:
                    continue
                if t >> 4 == 3:
                    n = (body[0] << 8) | body[1]
                    topic = body[2:2 + n].decode()
                    off = 2 + n
                    if (t >> 1) & 3:
                        w.write(bytes([0x40, 2]) + body[off:off + 2])
                        off += 2
                    self._on_message(topic, body[off:])
        finally:
            try:
                w.close()
            except Exception:
                pass

    def _on_message(self, topic, payload):
        val = to_float(payload)
        for en in self.subs.get(topic, []):
            reg = en["reg_out"]
            if en["stale"]:
                p = self.last_raw.get(reg)
                dup = p is not None and abs(p - val) < 1e-6
                self.last_raw[reg] = val
                if not dup:
                    self.last_seen[reg] = time.time()
                    self.frozen[reg] = False
                if self.frozen.get(reg):
                    continue
            try:
                self.e.write_register(reg, val)
            except Exception as ex:
                print("[MQTT] écriture", reg, ex)

    def _watchdog(self, now):
        for entries in self.subs.values():
            for en in entries:
                if en["stale"]:
                    last = self.last_seen.get(en["reg_out"])
                    if last is not None and now - last > en["stale"]:
                        self.e.write_register(en["reg_out"], 0.0)
                        self.last_seen[en["reg_out"]] = now
                        self.frozen[en["reg_out"]] = True
