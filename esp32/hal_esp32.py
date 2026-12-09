"""HAL ESP32 (MicroPython) : relie le moteur transformé (plc_engine_mp) aux broches et au bus I²C.

Le moteur raisonne en identifiants logiques = numéros BCM de la carte d'E/S (ceux de gpio_config des projets).
Le profil de carte (resources/boards/*.json) donne la correspondance vers les GPIO de l'ESP32.
Aucune modification du moteur : le HAL se branche sur ses points d'extension (_init_hardware,
_read_hardware_analogs, _safe_state, _watchdog_*, on_update) et fournit un faux « smbus » pour les ADS1115,
ce qui réutilise telles quelles les conversions NTC/PT100 du moteur.
"""
import machine
import time


class SMBusShim:
    """Sous-ensemble de smbus2 utilisé par le moteur (écriture/lecture de blocs I²C)."""
    def __init__(self, i2c):
        self.i2c = i2c

    def write_i2c_block_data(self, addr, reg, data):
        self.i2c.writeto_mem(addr, reg, bytes(data))

    def read_i2c_block_data(self, addr, reg, n):
        return list(self.i2c.readfrom_mem(addr, reg, n))


def logical_map(profile):
    """identifiant logique (BCM) -> GPIO ESP32, d'après le profil de carte."""
    m = {}
    l2p = profile.get("logical_to_physical", {})
    for sect in ("relay_k", "tor"):
        for _k, e in l2p.get(sect, {}).items():
            if e.get("esp_gpio") is not None:
                m[int(e["logical"])] = int(e["esp_gpio"])
    return m


class Pulses:
    """Entrées impulsionnelles (compteurs S0, débitmètres) : « GPIO:RFxxx[:antirebond_ms], ... ».

    GPIO = identifiant logique de la carte d'E/S s'il existe dans le profil, sinon numéro de GPIO de l'ESP32.
    Chaque front descendant (contact vers GND, pull-up interne) incrémente un compteur par interruption ; le registre
    RFxxx reçoit ce compteur à chaque scan. Écrire une valeur dans RFxxx (ex. 0 depuis le synoptique) remet le compteur à
    cette valeur. L'anti-rebond est de 5 ms par défaut.
    """
    def __init__(self, engine, spec, lmap):
        self.engine = engine
        self.items = []                 # [st, ref, pin, dernier_écrit] ; st = [compteur, dernier_ms, antirebond_ms]
        self.errors = []
        for part in str(spec or "").replace(";", ",").split(","):
            part = part.strip()
            if not part:
                continue
            try:
                f = [x.strip() for x in part.split(":")]
                gp, ref = int(f[0]), f[1].upper()
                if not ref.startswith("RF"):
                    raise ValueError("registre RFxxx attendu")
                deb = int(f[2]) if len(f) > 2 and f[2] else 5
                esp = lmap.get(gp, gp)
                st = [0, time.ticks_ms(), max(0, deb)]
                pin = machine.Pin(esp, machine.Pin.IN, machine.Pin.PULL_UP)
                pin.irq(trigger=machine.Pin.IRQ_FALLING, handler=self._handler(st))
                self.items.append([st, ref, pin, 0])
            except Exception as ex:
                self.errors.append("%s : %s" % (part, ex))

    @staticmethod
    def _handler(st):
        def h(_p):
            t = time.ticks_ms()
            if time.ticks_diff(t, st[1]) >= st[2]:
                st[0] += 1
                st[1] = t
        return h

    def sync(self):
        regs = self.engine.registers
        for it in self.items:
            st, ref = it[0], it[1]
            cur = regs.get(ref)
            if cur is not None and int(cur) != it[3]:        # écriture externe (remise à zéro, préchargement)
                st[0] = int(cur)
            it[3] = st[0]
            regs[ref] = float(st[0])


class Esp32Hal:
    def __init__(self, engine, profile, wdt_ms=8000, use_i2c=True, i2c_freq=100000, pulses=None):
        self.engine = engine
        self.profile = profile
        self.map = logical_map(profile)
        self.pins = {}            # id logique -> machine.Pin
        self.last = {}            # id logique -> dernier niveau écrit (sorties)
        self.wdt = None
        self.wdt_ms = wdt_ms
        self.unmapped = []
        self.i2c = None
        if use_i2c:
            i2c = profile.get("logical_to_physical", {}).get("i2c", {})
            if i2c.get("sda") is not None and i2c.get("scl") is not None:
                self.i2c = machine.I2C(0, sda=machine.Pin(i2c["sda"]), scl=machine.Pin(i2c["scl"]), freq=i2c_freq)
        self._setup_pins()
        self.pulses = Pulses(engine, pulses, self.map) if pulses else None
        self._hook_engine()

    # ── broches ──────────────────────────────────────────────────────────────
    def _setup_pins(self):
        for lid, cfg in self.engine.gpio.items():
            lid = int(lid)
            esp = self.map.get(lid)
            if esp is None:
                self.unmapped.append(lid)
                continue
            if cfg.get("mode") == "output":
                active_low = cfg.get("active_low", True)
                off = 1 if active_low else 0
                p = machine.Pin(esp, machine.Pin.OUT, value=off)      # relais relâché dès l'init
                self.last[lid] = off
            else:
                p = machine.Pin(esp, machine.Pin.IN, machine.Pin.PULL_UP)
            self.pins[lid] = p

    def apply_outputs(self):
        for lid, p in self.pins.items():
            cfg = self.engine.gpio.get(lid) or self.engine.gpio.get(str(lid))
            if not cfg or cfg.get("mode") != "output":
                continue
            on = bool(cfg.get("value"))
            active_low = cfg.get("active_low", True)
            level = (0 if on else 1) if active_low else (1 if on else 0)
            if self.last.get(lid) != level:
                p.value(level)
                self.last[lid] = level

    def read_inputs(self):
        for lid, p in self.pins.items():
            cfg = self.engine.gpio.get(lid) or self.engine.gpio.get(str(lid))
            if cfg and cfg.get("mode") == "input":
                cfg["value"] = (p.value() == 0)          # pull-up : contact fermé = niveau bas = vrai

    def all_off(self):
        for lid, p in self.pins.items():
            cfg = self.engine.gpio.get(lid) or self.engine.gpio.get(str(lid))
            if cfg and cfg.get("mode") == "output":
                off = 1 if cfg.get("active_low", True) else 0
                p.value(off)
                self.last[lid] = off
                cfg["value"] = False

    # ── branchement sur le moteur ────────────────────────────────────────────
    def _hook_engine(self):
        e = self.engine
        if self.i2c is not None:
            e._smbus = SMBusShim(self.i2c)
            e._smbus_ok = True
        e._init_hardware = lambda: None                     # déjà fait ici
        orig_read = e._read_hardware_analogs

        def read_hw():
            self.read_inputs()
            if self.pulses:
                self.pulses.sync()
            orig_read()
        e._read_hardware_analogs = read_hw
        e._safe_state = self._safe_state
        e._watchdog_open = self._wdt_open
        e._watchdog_kick = self._wdt_kick
        e._watchdog_close = lambda: None                    # un WDT MicroPython ne s'arrête pas
        prev = e.on_update

        def after_scan(snap):
            self.apply_outputs()
            if prev:
                prev(snap)
        e.on_update = after_scan

    def _safe_state(self):
        self.all_off()

    def _wdt_open(self):
        if self.wdt is None and self.wdt_ms:
            self.wdt = machine.WDT(timeout=self.wdt_ms)

    def _wdt_kick(self):
        if self.wdt is not None:
            self.wdt.feed()
