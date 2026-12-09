"""Réseau au démarrage (MicroPython) : Ethernet filaire, Wi-Fi station, IP fixe, heure NTP, fuseau.

config.json : {"wifi": {"ssid": "...", "password": "..."}, "hostname": "plc-esp32", "ntp": "pool.ntp.org",
               "tz_std_hours": 1, "tz_eu_dst": true, "token": "...", "port": 80,
               "ip": "192.168.1.60,255.255.255.0,192.168.1.1,192.168.1.1",
               "ethernet": {...}}
· ip : « ip[,masque[,passerelle[,dns]]] » ; vide = DHCP. S'applique à l'interface Ethernet si elle est configurée,
  sinon au Wi-Fi. Masque par défaut 255.255.255.0 ; passerelle et DNS par défaut x.y.z.1.
· ethernet : arguments de network.LAN(). Les valeurs sont converties : "phy_type": "PHY_IP101" → network.PHY_IP101,
  les clés cs, int, reset, power, mdc, mdio, ref_clk entières → machine.Pin(n), "spi": {"id": 1, "sck": 12, "mosi": 11,
  "miso": 13, "baudrate": 20000000} → machine.SPI(...).
  ESP32-P4 (RMII, ex. PHY IP101) : {"phy_type": "PHY_IP101", "phy_addr": 1, "mdc": 31, "mdio": 52, "power": 51}
  W5500 (SPI)                   : {"spi": {"id": 1, "sck": 12, "mosi": 11, "miso": 13}, "phy_type": "PHY_W5500",
                                   "phy_addr": 1, "cs": 10, "int": 4}
Si l'Ethernet ne monte pas dans le délai, le Wi-Fi (s'il est configuré) prend le relais.
Non testé sur matériel (testé sous MicroPython avec un faux module network).
"""
import time

IFACES = {}                 # "eth" / "wifi" -> interface ; lu par /api/info
_PIN_KEYS = ("cs", "int", "reset", "power", "mdc", "mdio", "ref_clk")


def parse_ip(spec):
    """« ip[,masque[,passerelle[,dns]]] » → (ip, masque, passerelle, dns) ou None (DHCP)."""
    if not spec or not str(spec).strip():
        return None
    p = [x.strip() for x in str(spec).replace(";", ",").split(",") if x.strip()]
    ip = p[0]
    mask = p[1] if len(p) > 1 else "255.255.255.0"
    gw = p[2] if len(p) > 2 else ".".join(ip.split(".")[:3] + ["1"])
    dns = p[3] if len(p) > 3 else gw
    if len(ip.split(".")) != 4:
        raise ValueError("adresse IP invalide : %s" % ip)
    return (ip, mask, gw, dns)


def lan_kwargs(spec):
    """JSON (dict ou texte) → arguments de network.LAN, avec conversion des broches / SPI / constantes PHY."""
    import json
    import machine
    import network
    kw = json.loads(spec) if isinstance(spec, str) else dict(spec or {})
    out = {}
    for k, v in kw.items():
        if k == "spi" and isinstance(v, dict):
            d = dict(v)
            sid = d.pop("id", 1)
            for pk in ("sck", "mosi", "miso"):
                if pk in d:
                    d[pk] = machine.Pin(d[pk])
            out[k] = machine.SPI(sid, **d)
        elif k in _PIN_KEYS and isinstance(v, int):
            out[k] = machine.Pin(v)
        elif k == "phy_type" and isinstance(v, str):
            out[k] = getattr(network, v)
        else:
            out[k] = v
    return out


def _wait(iface, timeout_s):
    t0 = time.time()
    while not iface.isconnected() and time.time() - t0 < timeout_s:
        time.sleep(0.25)
    return iface.isconnected()


def start(cfg, profile=None, timeout_s=20):
    try:
        import network
    except ImportError:
        return None                                      # exécution hors carte (tests)
    import datetime as _dt
    _dt.TZ_STD_HOURS = cfg.get("tz_std_hours", 1)
    _dt.TZ_EU_DST = cfg.get("tz_eu_dst", True)
    try:
        network.hostname(cfg.get("hostname", "plc-esp32"))
    except Exception:
        pass
    static = None
    try:
        static = parse_ip(cfg.get("ip"))
    except Exception:
        pass                                             # IP invalide : DHCP
    eth_ok = False
    if cfg.get("ethernet"):
        try:
            lan = network.LAN(**lan_kwargs(cfg["ethernet"]))
            lan.active(True)
            if static:
                lan.ifconfig(static)
            IFACES["eth"] = lan
            eth_ok = _wait(lan, timeout_s)
        except Exception as ex:
            IFACES["eth_error"] = str(ex)
    w = cfg.get("wifi") or {}
    if w.get("ssid") and not (eth_ok and not cfg.get("wifi_always", False)):
        wlan = network.WLAN(network.STA_IF)
        wlan.active(True)
        if static and not cfg.get("ethernet"):
            try:
                wlan.ifconfig(static)                    # avant connect() : pas de DHCP
            except Exception:
                pass
        if not wlan.isconnected():
            wlan.connect(w["ssid"], w.get("password", ""))
            _wait(wlan, timeout_s)
        IFACES["wifi"] = wlan
    if any(i.isconnected() for k, i in IFACES.items() if hasattr(i, "isconnected")):
        try:
            import ntptime
            ntptime.host = cfg.get("ntp", "pool.ntp.org")
            ntptime.settime()
        except Exception:
            pass                                         # sans heure valide, les blocs horaires restent à l'heure RTC
    return IFACES.get("eth") or IFACES.get("wifi")


def status():
    out = {}
    for k, i in IFACES.items():
        if not hasattr(i, "isconnected"):
            out[k] = str(i)
            continue
        try:
            out[k] = {"connected": bool(i.isconnected()), "ifconfig": list(i.ifconfig())}
        except Exception as ex:
            out[k] = {"error": str(ex)}
    return out
