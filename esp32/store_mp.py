"""Stockage et services de données de l'ESP32 (MicroPython) : calibration, recettes, sauvegardes, historique.

Équivalents compacts de rpi_server/calibration.py, recipes.py, backup_manager.py et de l'historisation du RPi
(SQLite → tampons circulaires en RAM). Mêmes formats de fichiers et mêmes réponses JSON que le serveur RPi.
"""
import json
import os
import time
from array import array

import datetime as _dt


def now_unix():
    """Secondes depuis 1970 (le port ESP32 compte depuis 2000)."""
    t = time.time()
    try:
        if time.gmtime(0)[0] == 2000:
            t += 946684800
    except Exception:
        pass
    return int(t)


def local_iso():
    d = _dt.datetime.now()
    return d.strftime("%Y-%m-%dT%H:%M:%S")


def local_stamp():
    return _dt.datetime.now().strftime("%Y%m%d_%H%M%S")


def exists(path):
    try:
        os.stat(path)
        return True
    except OSError:
        return False


def mkdirs(path):
    cur = "/" if path.startswith("/") else ""
    for part in path.strip("/").split("/"):
        cur = (cur + ("" if cur in ("", "/") else "/") + part)
        try:
            os.mkdir(cur)
        except OSError:
            pass


def jload(path, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def jsave(path, obj):
    """Écriture atomique (fichier temporaire puis renommage)."""
    if "/" in path:
        mkdirs(path.rsplit("/", 1)[0])
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f)
    try:
        os.remove(path)
    except OSError:
        pass
    os.rename(tmp, path)


DEFAULT_CAL = {"name": "", "offset": 0.0, "gain": 1.0, "alarm_high": 90.0, "alarm_low": 3.0, "unit": "°C", "enabled": True}


class Calibration:
    def __init__(self, path="calibration.json"):
        self.path = path
        self._data = jload(path, {}) or {}

    def get(self, ch):
        b = dict(DEFAULT_CAL)
        b.update(self._data.get(ch, {}))
        if not b["name"]:
            b["name"] = ch
        return b

    def get_all(self):
        return {"ANA%d" % i: self.get("ANA%d" % i) for i in range(12)}

    def set(self, ch, data):
        if not ch.startswith("ANA"):
            return False
        cal = dict(DEFAULT_CAL)
        cal.update(self._data.get(ch, {}))
        for k in ("name", "offset", "gain", "alarm_high", "alarm_low", "unit", "enabled"):
            if k in data:
                if k in ("offset", "gain", "alarm_high", "alarm_low"):
                    cal[k] = float(data[k])
                elif k == "enabled":
                    cal[k] = bool(data[k])
                else:
                    cal[k] = str(data[k])
        self._data[ch] = cal
        jsave(self.path, self._data)
        return True

    def apply(self, ch, raw):
        if raw is None or raw != raw:
            return raw
        c = self.get(ch)
        return raw * c["gain"] + c["offset"] if c["enabled"] else raw

    def get_name(self, ch):
        return self.get(ch)["name"] or ch

    def get_alarms(self, ch):
        c = self.get(ch)
        return c["alarm_high"], c["alarm_low"]

    def apply_snapshot(self, s):
        """Applique offset / gain / nom sur un snapshot (mutation en place), comme le serveur RPi."""
        for ch, info in (s.get("analog") or {}).items():
            raw = info.get("celsius")
            if raw is not None and raw == raw:
                info["celsius"] = round(self.apply(ch, raw), 2)
                info["celsius_raw"] = round(raw, 2)
                nm = self.get_name(ch)
                if nm and nm != ch:
                    info["name"] = nm
        return s


class Recipes:
    def __init__(self, path="recipes.json"):
        self.path = path
        self._data = jload(path, {}) or {}

    def get_all(self):
        return dict(self._data)

    def save_recipe(self, name, description, setpoints, memory=None, dv=None):
        if not str(name).strip():
            return False
        self._data[name] = {"description": description, "created": local_iso(),
                            "setpoints": {k: float(v) for k, v in (setpoints or {}).items()},
                            "memory": memory or {}, "dv": dv or {}}
        jsave(self.path, self._data)
        return True

    def delete_recipe(self, name):
        if name in self._data:
            del self._data[name]
            jsave(self.path, self._data)
            return True
        return False

    def apply(self, name, engine):
        r = self._data.get(name)
        if not r:
            return False
        for ref, v in r.get("setpoints", {}).items():
            if ref.startswith("RF"):
                engine.registers[ref] = float(v)
        for ref, v in r.get("memory", {}).items():
            if ref.startswith("M"):
                engine.memory[ref] = bool(v)
        for vn, v in r.get("dv", {}).items():
            engine.force_dv(vn, bool(v))
        return True

    def snapshot_from_engine(self, engine, name, description=""):
        regs = dict(engine.registers)
        mems = {k: v for k, v in engine.memory.items() if v}
        dvs = {k: bool(v) for k, v in engine.snapshot().get("dv_vars", {}).items()}
        return self.save_recipe(name, description, regs, mems, dvs)


class Backups:
    """Sauvegardes versionnées du programme (backups/programme_AAAAMMJJ_HHMMSS.json), les plus récentes d'abord."""
    def __init__(self, directory="backups", keep=10):
        self.dir = directory
        self.keep = keep
        mkdirs(directory)

    def _ids(self):
        out = []
        try:
            for n in os.listdir(self.dir):
                if n.startswith("programme_") and n.endswith(".json"):
                    out.append(n[:-5])
        except OSError:
            pass
        return sorted(out, reverse=True)

    def list_backups(self):
        res = []
        for i in self._ids():
            p = "%s/%s.json" % (self.dir, i)
            d = jload(p, None)
            if d is None:
                continue
            prog = d.get("program", d) if isinstance(d, dict) else d
            res.append({"id": i, "filename": i + ".json", "size": os.stat(p)[6],
                        "date": d.get("date", "") if isinstance(d, dict) else "",
                        "blocks": len(prog) if isinstance(prog, list) else "?",
                        "label": d.get("label", "") if isinstance(d, dict) else ""})
        return res

    def save(self, program, label=""):
        ts = local_stamp()
        stem = "programme_" + ts
        date = local_iso()
        jsave("%s/%s.json" % (self.dir, stem), {"label": label or ts, "date": date, "blocks": len(program), "program": program})
        for old in self._ids()[self.keep:]:
            try:
                os.remove("%s/%s.json" % (self.dir, old))
            except OSError:
                pass
        return {"id": stem, "filename": stem + ".json", "date": date, "blocks": len(program), "label": label}

    def restore(self, bid):
        d = jload("%s/%s.json" % (self.dir, bid), None)
        if d is None:
            return None
        prog = d.get("program", d) if isinstance(d, dict) else d
        return prog if isinstance(prog, list) else None

    def delete(self, bid):
        try:
            os.remove("%s/%s.json" % (self.dir, bid))
            return True
        except OSError:
            return False

    def get_path(self, bid):
        p = "%s/%s.json" % (self.dir, bid)
        return p if exists(p) else None

    def auto_save_on_deploy(self, program):
        return self.save(program, label="Auto — déploiement")


class History:
    """Historique en RAM (tampons circulaires de flottants 32 bits) : canaux analogiques + variables suivies.

    Perdu au redémarrage de la carte (pas d'usure de la flash). Les variables suivies sont celles des widgets
    « courbe » du synoptique et celles demandées par les pages ; la liste est conservée dans hist_refs.json.
    """
    def __init__(self, points=720, period_s=30, max_series=24, refs_path="hist_refs.json"):
        self.n = max(8, int(points))
        self.period = max(1, int(period_s))
        self.max_series = max_series
        self.refs_path = refs_path
        self.ts = array("I", [0] * self.n)
        self.series = {}                 # nom -> array('f')
        self.head = 0                    # prochaine case
        self.count = 0
        self._last = 0
        self.refs = set(jload(refs_path, []) or [])

    def track(self, ref):
        if ref and ref not in self.refs and len(self.refs) < self.max_series:
            self.refs.add(ref)
            try:
                jsave(self.refs_path, sorted(self.refs))
            except Exception:
                pass

    def sample(self, engine, force=False, snap=None):
        t = now_unix()
        if not force and time.time() - self._last < self.period:
            return False
        self._last = time.time()
        vals = {}
        for ch, v in list(engine.analog.items()):
            c = v.get("celsius") if isinstance(v, dict) else None
            if c is not None and c == c:
                vals[ch] = float(c)
        for ref in self.refs:
            v = self.read_ref(engine, ref, snap)
            if v is not None:
                vals[ref] = v
        for k in vals:
            if k not in self.series and len(self.series) < self.max_series + 16:
                nan = float("nan")
                self.series[k] = array("f", [nan] * self.n)
        i = self.head
        self.ts[i] = t
        for k, arr in self.series.items():
            arr[i] = vals.get(k, float("nan"))
        self.head = (i + 1) % self.n
        self.count = min(self.count + 1, self.n)
        return True

    @staticmethod
    def read_ref(e, ref, snap=None):
        try:
            if ref.startswith("RF"):
                return float(e.registers.get(ref, 0.0))
            if ref.startswith("M") and ref[1:].isdigit():
                return 1.0 if e.memory.get(ref) else 0.0
            sn = snap if snap is not None else e.snapshot()
            for grp in ("av_vars", "dv_vars"):
                if ref in sn[grp]:
                    return float(sn[grp][ref])
        except Exception:
            pass
        return None

    def get(self, name, hours=24):
        """[(ts, valeur)] chronologique pour la série `name` sur les `hours` dernières heures."""
        arr = self.series.get(name)
        if arr is None:
            return []
        since = now_unix() - int(hours * 3600)
        out = []
        start = (self.head - self.count) % self.n
        for j in range(self.count):
            i = (start + j) % self.n
            v = arr[i]
            if v == v and self.ts[i] >= since:
                out.append((self.ts[i], v))
        return out
