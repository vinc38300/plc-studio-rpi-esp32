"""Serveur HTTP de l'ESP32 (MicroPython, asyncio).

· API REST compatible avec le sous-ensemble du serveur RPi utilisé par le studio : /api/state, /api/status, /api/program,
  /api/plc/*, /api/gpio/write, /api/av/*, /api/dv/*, /api/register/write, /api/analog/sim ; ajouts ESP32 : /api/info,
  /api/files/<nom>, /api/reboot.
· Les routes « web » (pages SCADA / synoptique, historique, recettes, sauvegardes, calibration, rapports, Telegram,
  connexion) sont fournies par web_mp.Web, branché sur self.web ; la page Invité par guest_mp.Guest sur un second port.

Sécurité : « Authorization: Bearer <jeton> » ou, si l'authentification web est activée, cookie de session (connexion).
Fichiers, redémarrage et envoi de programme : jeton uniquement. Voir _allowed().
"""
import json
import time
try:
    import asyncio
except ImportError:
    import uasyncio as asyncio

VERSION = "esp32-rt 0.2"
MAX_BODY = 1024 * 1024
RUNTIME_FILES = ("plc_engine_mp.py", "hal_esp32.py", "runtime.py", "server_mp.py", "netboot.py", "store_mp.py",
                 "web_mp.py", "guest_mp.py", "tg_mp.py", "mqtt_mp.py", "services_mp.py", "board.json", "program.json",
                 "gpio_config.json", "analog_config.json", "config.json", "synoptic.json",
                 "threading.py", "typing.py", "logging.py", "traceback.py", "datetime.py", "statistics.py")
FILES_OK = RUNTIME_FILES            # compatibilité
_NAME_CH = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"


def file_ok(name):
    if name in RUNTIME_FILES:
        return True
    if name.startswith("web/") and 4 < len(name) < 70 and ".." not in name:
        return all(c in _NAME_CH for c in name[4:])
    return False


def jsonable(o):
    if isinstance(o, dict):
        return {str(k): jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [jsonable(v) for v in o]
    if isinstance(o, float):
        return None if (o != o or o in (float("inf"), float("-inf"))) else o
    if o is None or isinstance(o, (bool, int, str)):
        return o
    return str(o)


def unquote(s):
    s = s.replace("+", " ")
    if "%" not in s:
        return s
    out = bytearray()
    b = s.encode()
    i, n = 0, len(b)
    while i < n:
        c = b[i]
        if c == 37 and i + 2 < n:
            try:
                out.append(int(b[i + 1:i + 3], 16))
                i += 3
                continue
            except ValueError:
                pass
        out.append(c)
        i += 1
    return bytes(out).decode()


def parse_qs(qs):
    q = {}
    for part in qs.split("&"):
        if part:
            k, _, v = part.partition("=")
            q[unquote(k)] = unquote(v)
    return q


def _write_atomic(path, data):
    import os
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    try:
        os.remove(path)
    except OSError:
        pass
    os.rename(tmp, path)


def _md5hex(path):
    import hashlib
    h = hashlib.md5()
    with open(path, "rb") as f:
        while True:
            b = f.read(1024)
            if not b:
                break
            h.update(b)
    return "".join("%02x" % c for c in h.digest())


REASON = {200: "OK", 204: "No Content", 302: "Found", 304: "Not Modified", 400: "Bad Request", 401: "Unauthorized",
          403: "Forbidden", 404: "Not Found", 413: "Payload Too Large", 429: "Too Many Requests",
          500: "Internal Server Error"}


async def http_send(writer, res, cors=True):
    """res : ("j", code, obj, headers) | ("b", code, bytes, ctype, headers) | ("f", code, path, ctype, headers)
             | ("r", code, location, headers)."""
    kind, code = res[0], res[1]
    hdrs, body, path, ctype = [], b"", None, "application/json"
    if kind == "j":
        body = b"" if res[2] is None else json.dumps(jsonable(res[2])).encode()
        hdrs = res[3] if len(res) > 3 and res[3] else []
    elif kind == "b":
        body, ctype = res[2], res[3]
        if isinstance(body, str):
            body = body.encode()
        hdrs = res[4] if len(res) > 4 and res[4] else []
    elif kind == "f":
        path, ctype = res[2], res[3]
        hdrs = res[4] if len(res) > 4 and res[4] else []
    elif kind == "r":
        hdrs = [("Location", res[2])] + (res[3] if len(res) > 3 and res[3] else [])
    size = len(body)
    gz = False
    if path is not None:
        import os
        try:
            size = os.stat(path)[6]
        except OSError:
            return await http_send(writer, ("j", 404, {"error": "fichier absent"}), cors)
        gz = path.endswith(".gz")
    head = "HTTP/1.1 %d %s\r\nContent-Type: %s\r\nContent-Length: %d\r\nConnection: close\r\n" % (
        code, REASON.get(code, "OK"), ctype, size)
    if gz:
        head += "Content-Encoding: gzip\r\n"
    if cors and kind == "j":
        head += ("Access-Control-Allow-Origin: *\r\nAccess-Control-Allow-Headers: Content-Type, Authorization, X-Md5\r\n"
                 "Access-Control-Allow-Methods: GET, POST, PUT, OPTIONS\r\n")
    for k, v in hdrs:
        head += "%s: %s\r\n" % (k, v)
    writer.write((head + "\r\n").encode())
    if path is None:
        writer.write(body)
        await writer.drain()
        return
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024)
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()


async def read_head(reader):
    """→ (méthode, chemin, requête, en-têtes) ou None."""
    line = await reader.readline()
    if not line:
        return None
    parts = line.decode().split()
    if len(parts) < 2:
        return None
    path, _, qs = parts[1].partition("?")
    hdr = {}
    while True:
        h = await reader.readline()
        if not h or h in (b"\r\n", b"\n"):
            break
        k, _, v = h.decode().partition(":")
        hdr[k.strip().lower()] = v.strip()
    return parts[0], path, parse_qs(qs), hdr


async def read_body(reader, n):
    raw = bytearray()
    while len(raw) < n:
        chunk = await reader.read(min(2048, n - len(raw)))
        if not chunk:
            break
        raw += chunk
    return bytes(raw)


def peer(writer):
    try:
        p = writer.get_extra_info("peername")
        return p[0] if p else "?"
    except Exception:
        return "?"


async def close(writer):
    try:
        writer.close()
        await writer.wait_closed()
    except Exception:
        pass


async def serve_http(handler, host, port):
    srv = await asyncio.start_server(handler, host, port)
    while True:
        await asyncio.sleep(3600)


class Server:
    def __init__(self, engine, hal=None, profile=None, token=None, program_path="program.json",
                 on_reboot=None, open_writes=False):
        self.e = engine
        self.hal = hal
        self.profile = profile or {}
        self.token = token
        self.open_writes = open_writes      # True : écritures opérateur (AV/DV/GPIO) sans jeton ; le reste reste protégé
        self.program_path = program_path
        self.on_reboot = on_reboot
        self.t0 = time.time()
        self._pending_reboot = False
        self.web = None                     # web_mp.Web
        self.extra_info = None              # callable -> dict (réseau, services)
        self.on_program = []                # callbacks(program) après un déploiement

    # ── autorisations ────────────────────────────────────────────────────────
    def _allowed(self, method, path, hdr):
        bearer = bool(self.token) and hdr.get("authorization", "") == "Bearer " + self.token
        web = self.web
        auth_on = bool(web and web.auth.enabled)
        sess = bool(web and web.auth.check(hdr))
        if method in ("POST", "PUT"):
            if path == "/api/login":
                return True
            if not self.token and not auth_on:
                return True                  # comportement historique : sans jeton, tout est ouvert
            if bearer:
                return True
            only_token = path.startswith("/api/files/") or path in ("/api/program", "/api/reboot")
            if sess and not only_token:
                return True
            critical = only_token or path in ("/api/plc/start", "/api/plc/stop", "/api/plc/scan_time")
            return bool(self.open_writes) and not critical and not auth_on
        if path.startswith("/api/files/"):
            return bearer                    # lecture des fichiers de la carte (config.json…) : jeton uniquement
        if auth_on and not web.auth.open_reads and not (bearer or sess):
            return path in ("/api/auth/status", "/api/info", "/login") or path.startswith("/static/")
        return True

    # ── routes JSON de base ──────────────────────────────────────────────────
    def route(self, method, path, body):
        e = self.e
        if method == "GET":
            if path == "/api/state":
                return 200, e.snapshot()
            if path == "/api/status":
                s = e.snapshot()
                return 200, {"ok": True, "running": s["running"], "cycle": s["cycle"], "error": s["error"],
                             "on_rpi": False, "target": "esp32"}
            if path == "/api/analog":
                return 200, e.analog
            if path == "/api/program":
                return 200, e.program
            if path == "/api/av/read":
                return 200, dict(e.snapshot()["av_vars"])
            if path == "/api/dv/read":
                return 200, dict(e.snapshot()["dv_vars"])
            if path == "/api/info":
                return 200, self.info()
            return 404, {"error": "inconnu"}
        d = body if isinstance(body, dict) else {}
        if path == "/api/program":
            if not isinstance(body, list):
                return 400, {"error": "programme compilé (liste de blocs) attendu"}
            e.load_program(body)
            _write_atomic(self.program_path, json.dumps(body).encode())
            if not e._running:
                e.start()
            for cb in self.on_program:
                try:
                    cb(body)
                except Exception as ex:
                    print("on_program :", ex)
            return 200, {"ok": True, "blocks": len(body)}
        if path == "/api/plc/start":
            e.start()
            return 200, {"ok": True}
        if path == "/api/plc/stop":
            e.stop()
            return 200, {"ok": True}
        if path == "/api/plc/scan_time":
            ms = max(10, min(int(d.get("ms", 500)), 5000))
            e.scan_time_ms = ms
            return 200, {"ok": True, "ms": ms}
        if path in ("/api/gpio/write", "/api/gpio"):
            pin = int(d.get("pin", 0))
            val = bool(int(d.get("value", 0)))
            if val:
                e._gpio_force[pin] = True
            else:
                e._gpio_force.pop(pin, None)
            e.write_signal(pin, val)
            if self.hal:
                self.hal.apply_outputs()
            return 200, {"ok": True, "pin": pin, "value": val}
        if path == "/api/av/write":
            vn = d.get("varname", "")
            if not vn:
                return 400, {"error": "varname manquant"}
            e.write_av(vn, float(d.get("value", 0.0)))
            return 200, {"ok": True, "varname": vn, "value": float(d.get("value", 0.0))}
        if path == "/api/dv/write":
            vn = d.get("varname", "")
            raw = d.get("value", False)
            val = (raw.lower() not in ("0", "false", "")) if isinstance(raw, str) else bool(raw)
            if not vn:
                return 400, {"error": "varname manquant"}
            e.write_dv(vn, val)
            return 200, {"ok": True, "varname": vn, "value": val}
        if path == "/api/register/write":
            ref = d.get("ref", "")
            if not str(ref).startswith("RF"):
                return 400, {"error": "Ref invalide"}
            e.registers[ref] = float(d.get("value", 0.0))
            return 200, {"ok": True, "ref": ref, "value": e.registers[ref]}
        if path == "/api/analog/sim":
            if "celsius" in d:
                e.set_analog_celsius(d.get("ref", ""), float(d["celsius"]))
            else:
                e.set_analog_celsius(d.get("ref", ""), float(d.get("value", 0.0)))
            return 200, {"ok": True}
        if path == "/api/reboot":
            self._pending_reboot = bool(self.on_reboot)      # exécuté après l'envoi de la réponse
            return 200, {"ok": True, "reboot": self._pending_reboot}
        return 404, {"error": "inconnu"}

    def dispatch(self, method, path, q, body):
        """Routes JSON : d'abord celles de la couche web, puis les routes de base."""
        if self.web:
            r = self.web.json_api(method, path, q, body)
            if r is not None:
                return r
        return self.route(method, path, body)

    def info(self):
        info = {"version": VERSION, "board": self.profile.get("id"), "mcu": self.profile.get("mcu"),
                "uptime_s": int(time.time() - self.t0), "scan_ms": self.e.scan_time_ms,
                "adaptive_dt": bool(getattr(self.e, "adaptive_dt", False))}
        try:
            import gc
            info["mem_free"] = gc.mem_free()
        except Exception:
            pass
        if self.extra_info:
            try:
                info.update(self.extra_info())
            except Exception:
                pass
        md5 = {}
        try:
            import os
            names = list(RUNTIME_FILES)
            try:
                names += ["web/" + n for n in os.listdir("web")]
            except OSError:
                pass
            for n in names:
                try:
                    md5[n] = _md5hex(n)
                except OSError:
                    pass
        except ImportError:
            pass
        info["md5"] = md5
        return info

    async def put_stream(self, reader, name, n, md5hex):
        """Réception d'un fichier par blocs (pas de copie complète en RAM) ; md5 vérifié avant le remplacement."""
        import os
        import hashlib
        if not file_ok(name):
            await read_body(reader, n)
            return 400, {"error": "fichier non autorisé"}
        if "/" in name:
            from store_mp import mkdirs
            mkdirs(name.rsplit("/", 1)[0])
        tmp = name + ".tmp"
        h = hashlib.md5()
        got = 0
        with open(tmp, "wb") as f:
            while got < n:
                chunk = await reader.read(min(2048, n - got))
                if not chunk:
                    break
                f.write(chunk)
                h.update(chunk)
                got += len(chunk)
        ok = got == n and (not md5hex or "".join("%02x" % c for c in h.digest()) == md5hex.lower())
        if not ok:
            try:
                os.remove(tmp)
            except OSError:
                pass
            return 400, {"error": "md5 différent" if got == n else "réception incomplète"}
        try:
            os.remove(name)
        except OSError:
            pass
        os.rename(tmp, name)
        return 200, {"ok": True, "file": name, "bytes": n}

    # ── HTTP ─────────────────────────────────────────────────────────────────
    async def handle(self, reader, writer):
        try:
            head = await read_head(reader)
            if head is None:
                return
            method, path, q, hdr = head
            n = int(hdr.get("content-length", "0") or 0)
            if method == "OPTIONS":
                return await http_send(writer, ("j", 204, None))
            if not self._allowed(method, path, hdr):
                await read_body(reader, min(n, MAX_BODY))
                return await http_send(writer, ("j", 401, {"error": "jeton requis" if not (self.web and self.web.auth.enabled)
                                                           else "connexion requise"}))
            if method == "GET" and path.startswith("/api/files/"):
                name = path[len("/api/files/"):]
                if name in ("config.json", "synoptic.json", "program.json") and file_ok(name):
                    return await http_send(writer, ("f", 200, name, "application/json", None))
                return await http_send(writer, ("j", 404, {"error": "fichier inconnu"}))
            if method in ("POST", "PUT") and path.startswith("/api/files/"):
                code, out = await self.put_stream(reader, path[len("/api/files/"):], n, hdr.get("x-md5"))
                return await http_send(writer, ("j", code, out))
            if n > MAX_BODY:
                return await http_send(writer, ("j", 413, {"error": "trop volumineux"}))
            raw = await read_body(reader, n) if n else b""
            if self.web:
                res = self.web.special(method, path, q, hdr, raw, peer(writer))
                if res is not None:
                    return await http_send(writer, res)
            body = None
            if raw:
                try:
                    body = json.loads(raw)
                except ValueError:
                    return await http_send(writer, ("j", 400, {"error": "JSON invalide"}))
            code, out = self.dispatch(method, path, q, body)
            await http_send(writer, ("j", code, out))
        except Exception as ex:
            try:
                await http_send(writer, ("j", 500, {"error": str(ex)}))
            except Exception:
                pass
        finally:
            await close(writer)
            if self._pending_reboot:
                self._pending_reboot = False
                await asyncio.sleep(0.3)
                self.on_reboot()

    async def serve(self, host="0.0.0.0", port=80):
        await serve_http(self.handle, host, port)
