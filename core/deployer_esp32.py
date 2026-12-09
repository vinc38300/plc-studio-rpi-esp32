"""core/deployer_esp32.py — déploiement vers une carte ESP32 (S3 / P4) exécutant le runtime MicroPython du studio.

Le programme compilé du studio est envoyé tel quel ; le moteur du studio (core/plc_engine.py) est transformé au
déploiement en source MicroPython (core/mpy_build.py) : plc_engine.py n'est jamais modifié.
Premier démarrage d'une carte neuve : export_bundle() puis copie USB (mpremote). Ensuite tout passe par le réseau.
"""
import gzip
import hashlib
import importlib.util
import json
import os
import re
import time
import urllib.error
import urllib.request

from core import mpy_build, boards

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ESP32_DIR = os.path.join(ROOT, "esp32")
SHIMS = ("threading.py", "typing.py", "logging.py", "traceback.py", "datetime.py", "statistics.py")
RUNTIME_SRC = ("hal_esp32.py", "runtime.py", "server_mp.py", "netboot.py", "store_mp.py", "web_mp.py", "guest_mp.py",
               "tg_mp.py", "mqtt_mp.py", "services_mp.py")
# fichiers connus des runtimes 0.1 (qui refusent tout autre nom) : envoyés en premier sur une carte ancienne
LEGACY_NAMES = ("plc_engine_mp.py", "hal_esp32.py", "runtime.py", "server_mp.py", "netboot.py", "board.json", "gpio_config.json",
                "analog_config.json", "config.json") + SHIMS
RPI_DIR = os.path.join(ROOT, "rpi_server")
_JINJA_MOBILE = '{% if mobile %}class="force-mobile"{% endif %}'
CONFIG_FILES = ("board.json", "gpio_config.json", "analog_config.json", "config.json")


def hash_password(salt: str, pwd: str, rounds: int = 1000) -> str:
    """Même algorithme que web_mp.hash_pw (le mot de passe n'est jamais envoyé en clair à la carte)."""
    d = (salt + pwd).encode()
    for _ in range(rounds):
        d = hashlib.sha256(d + salt.encode()).digest()
    return d.hex()


def prepare_device_config(cfg: dict) -> dict:
    """Remplace auth.password (clair) par salt + password_sha256 ; copie sans modifier l'original."""
    cfg = json.loads(json.dumps(cfg or {}))
    a = cfg.get("auth")
    if isinstance(a, dict) and a.get("password"):
        a["salt"] = os.urandom(8).hex()
        a["password_sha256"] = hash_password(a["salt"], a.pop("password"))
        a.setdefault("enabled", True)
    return cfg


def _gz(data) -> bytes:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return gzip.compress(data, 9, mtime=0)


def build_web_assets(rpi_dir: str = None) -> dict:
    """Pages web de la carte {"web/<nom>.gz": octets} : mêmes pages que le serveur RPi, rendues sans Flask.

    index / scada / synoptic (+ variante mobile) / page Invité (+ mobile) / synoptic_canvas.js / manifest / sw / icônes.
    """
    d = rpi_dir or RPI_DIR
    def tpl(n):
        with open(os.path.join(d, "templates", n), encoding="utf-8") as f:
            return f.read()
    out = {"web/index.html.gz": _gz(tpl("index.html")), "web/scada.html.gz": _gz(tpl("scada.html"))}
    syn = tpl("synoptic.html")
    if _JINJA_MOBILE not in syn:
        raise RuntimeError("synoptic.html : balise mobile introuvable (gabarit modifié ?)")
    normal, mobile = syn.replace(_JINJA_MOBILE, ""), syn.replace(_JINJA_MOBILE, 'class="force-mobile"')
    if "{%" in normal or "{{" in normal:
        raise RuntimeError("synoptic.html contient d'autres balises Jinja : adapter build_web_assets")
    out["web/synoptic.html.gz"], out["web/synoptic_m1.html.gz"] = _gz(normal), _gz(mobile)
    spec = importlib.util.spec_from_file_location("_rpi_guest", os.path.join(d, "guest.py"))
    g = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(g)
    for name, html in (("guest.html", normal), ("guest_m1.html", mobile)):
        h = re.sub(r"<script[^>]+socket\.io[^>]*>\s*</script>\s*", "", html, flags=re.I)
        h = h.replace("</head>", g._HEAD + "</head>", 1)
        h = h.replace("</body>", g._BODY + "</body>", 1) if "</body>" in h else h + g._BODY
        out["web/%s.gz" % name] = _gz(h)
    sd = os.path.join(d, "static")
    for n in ("synoptic_canvas.js", "manifest.json", "sw.js", "icon-192.png", "icon-512.png"):
        p = os.path.join(sd, n)
        if os.path.exists(p):
            with open(p, "rb") as f:
                out["web/%s.gz" % n] = _gz(f.read())
    return out


class DeployResult:
    def __init__(self, success: bool, message: str):
        self.success = success
        self.message = message

    def __bool__(self):
        return self.success


def _md5(b: bytes) -> str:
    return hashlib.md5(b).hexdigest()


def _jb(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


def build_files(board_id: str, gpio_config: dict, analog_config: dict, device_config: dict = None,
                engine_path: str = None, synoptic: dict = None, web: bool = True) -> dict:
    """Fichiers à placer sur la carte : {nom: bytes}. N'inclut pas program.json.
    web : pages web (web/*.gz) ; synoptic : synoptique du projet (synoptic.json)."""
    profile = boards.get_board(board_id)
    engine_path = engine_path or os.path.join(ROOT, "core", "plc_engine.py")
    with open(engine_path, encoding="utf-8") as f:
        engine_mp = mpy_build.transform(f.read())
    files = {"plc_engine_mp.py": engine_mp.encode("utf-8")}
    for n in RUNTIME_SRC:
        with open(os.path.join(ESP32_DIR, n), "rb") as f:
            files[n] = f.read()
    for n in SHIMS:
        with open(os.path.join(ESP32_DIR, "shims", n), "rb") as f:
            files[n] = f.read()
    files["board.json"] = _jb(profile)
    files["gpio_config.json"] = _jb(gpio_config or {})
    files["analog_config.json"] = _jb(analog_config or {})
    cfg = prepare_device_config(device_config)
    cfg["web"] = bool(web)
    files["config.json"] = _jb(cfg)
    if web:
        files.update(build_web_assets())
    if synoptic:
        files["synoptic.json"] = _jb(synoptic)
    return files


def export_bundle(dest_dir: str, board_id: str, gpio_config: dict, analog_config: dict,
                  device_config: dict = None, synoptic: dict = None, web: bool = True) -> list:
    """Écrit le runtime complet (+ main.py) dans un dossier, prêt pour `mpremote cp -r` (premier flash USB)."""
    os.makedirs(dest_dir, exist_ok=True)
    files = build_files(board_id, gpio_config, analog_config, device_config, synoptic=synoptic, web=web)
    with open(os.path.join(ESP32_DIR, "main.py"), "rb") as f:
        files["main.py"] = f.read()
    for n, data in files.items():
        os.makedirs(os.path.dirname(os.path.join(dest_dir, n)), exist_ok=True)
        with open(os.path.join(dest_dir, n), "wb") as f:
            f.write(data)
    return sorted(files)


class Esp32Deployer:
    def __init__(self, host: str, port: int = 80, token: str = "", log_cb=None, timeout: float = 15.0):
        self.base = "http://%s:%d" % (host, int(port))
        self.token = token or ""
        self.log = log_cb or (lambda m: None)
        self.timeout = timeout

    # ── HTTP ────────────────────────────────────────────────────────────────
    def _req(self, method, path, body=None, raw=None, headers=None, timeout=None):
        data = raw if raw is not None else (None if body is None else _jb(body))
        r = urllib.request.Request(self.base + path, data=data, method=method)
        if self.token:
            r.add_header("Authorization", "Bearer " + self.token)
        if body is not None:
            r.add_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            r.add_header(k, v)
        try:
            with urllib.request.urlopen(r, timeout=timeout or self.timeout) as f:
                txt = f.read()
                return f.status, (json.loads(txt) if txt else None)
        except urllib.error.HTTPError as e:
            txt = e.read()
            try:
                return e.code, json.loads(txt)
            except Exception:
                return e.code, {"error": txt.decode("utf-8", "replace")[:200]}

    def info(self) -> dict:
        code, d = self._req("GET", "/api/info")
        if code != 200:
            raise RuntimeError("info : HTTP %s" % code)
        return d

    def ping(self) -> DeployResult:
        try:
            i = self.info()
            return DeployResult(True, "%s — %s, %s, scan %s ms, mémoire libre %s" % (
                i.get("version"), i.get("mcu"), i.get("board"), i.get("scan_ms"), i.get("mem_free")))
        except Exception as e:
            return DeployResult(False, "carte injoignable : %s" % e)

    def status(self) -> dict:
        return self._req("GET", "/api/status")[1]

    def put_file(self, name: str, data: bytes) -> None:
        code, out = self._req("POST", "/api/files/" + name, raw=data, headers={"X-Md5": _md5(data)}, timeout=60)
        if code != 200:
            raise RuntimeError("envoi de %s refusé : %s" % (name, (out or {}).get("error", code)))

    def wait_online(self, timeout_s=60) -> bool:
        t0 = time.time()
        time.sleep(1.5)
        while time.time() - t0 < timeout_s:
            try:
                self.info()
                return True
            except Exception:
                time.sleep(1.0)
        return False

    # ── déploiement ─────────────────────────────────────────────────────────
    def remote_config(self):
        """config.json actuel de la carte (réglages faits depuis l'interface web : Telegram, MQTT, connexion…)."""
        try:
            code, d = self._req("GET", "/api/files/config.json")
            return d if code == 200 and isinstance(d, dict) else None
        except Exception:
            return None

    def _send(self, files, remote):
        sent = []
        for n, data in files.items():
            if remote.get(n) != _md5(data):
                self.put_file(n, data)
                sent.append(n)
        return sent

    @staticmethod
    def _needs_reboot(sent):
        return any(not (n.startswith("web/") or n == "synoptic.json") for n in sent)

    def update_runtime(self, files: dict) -> list:
        """Envoie moteur transformé + HAL + serveur + services + pages + configs (seulement ce qui a changé).
        Redémarre la carte si un fichier du runtime a changé (pas pour les seules pages / le synoptique)."""
        info = self.info()
        remote = info.get("md5", {})
        sent = []
        try:
            ver = float(str(info.get("version", "")).rsplit(" ", 1)[-1])
        except ValueError:
            ver = 0.0
        if ver < 0.2:                       # runtime 0.1 : il ne connaît que les anciens noms de fichiers
            first = {n: d for n, d in files.items() if n in LEGACY_NAMES}
            s1 = self._send(first, remote)
            if s1:
                self.log("[ESP32] ancien runtime détecté : mise à niveau (%s)" % ", ".join(s1))
                self._req("POST", "/api/reboot")
                if not self.wait_online():
                    raise RuntimeError("la carte ne répond plus après redémarrage")
                remote = self.info().get("md5", {})
                sent += s1
        sent += self._send(files, remote)
        if sent:
            self.log("[ESP32] fichiers mis à jour : " + ", ".join(sent))
        if self._needs_reboot(sent):
            self._req("POST", "/api/reboot")
            if not self.wait_online():
                raise RuntimeError("la carte ne répond plus après redémarrage")
            self.log("[ESP32] carte redémarrée")
        elif not sent:
            self.log("[ESP32] runtime déjà à jour")
        return sent

    def deploy(self, program: list, board_id: str, gpio_config: dict, analog_config: dict,
               device_config: dict = None, scan_ms: int = None, update_runtime: bool = True,
               synoptic: dict = None, web: bool = True, keep_remote_settings: bool = True) -> DeployResult:
        try:
            if not isinstance(program, list) or not program:
                return DeployResult(False, "programme compilé vide")
            profile = boards.get_board(board_id)
            miss = boards.unmapped_gpio(profile, gpio_config)
            if miss:
                self.log("[ESP32] ⚠ GPIO du projet sans correspondance dans la carte %s : %s" % (board_id, miss))
            cfg = dict(device_config or {})
            if keep_remote_settings:
                # réglages faits depuis la page web de la carte (Telegram, MQTT, connexion, Wi-Fi) : conservés
                # sauf s'ils sont fournis ici
                old = self.remote_config() or {}
                for k, v in old.items():
                    cfg.setdefault(k, v)
                if "auth" in old and isinstance(cfg.get("auth"), dict) and "password" not in cfg["auth"]:
                    cfg["auth"] = {**old["auth"], **cfg["auth"]}
            files = build_files(board_id, gpio_config, analog_config, cfg, synoptic=synoptic, web=web)
            if update_runtime:
                self.update_runtime(files)
            else:
                keep = tuple(CONFIG_FILES) + (("synoptic.json",) if "synoptic.json" in files else ())
                self.update_runtime({n: files[n] for n in keep})
            if scan_ms:
                self._req("POST", "/api/plc/scan_time", {"ms": int(scan_ms)})
            code, out = self._req("POST", "/api/program", program, timeout=60)
            if code != 200:
                return DeployResult(False, "programme refusé : %s" % (out or {}).get("error", code))
            self.log("[ESP32] programme déployé : %s blocs" % out.get("blocks"))
            return DeployResult(True, "Déployé sur %s (%s blocs)" % (self.base, out.get("blocks")))
        except Exception as e:
            return DeployResult(False, str(e))
