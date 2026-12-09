"""Faux module `network` pour tester netboot sous MicroPython unix."""
STA_IF = 0
PHY_IP101 = 10
PHY_W5500 = 11
CALLS = []

def hostname(n=None):
    CALLS.append(("hostname", n))

class _If:
    def __init__(self, name, **kw):
        self.name, self.kw, self._active, self._cfg, self._up = name, kw, False, ("0.0.0.0",) * 4, False
        CALLS.append((name, kw))
    def active(self, a=None):
        if a is not None:
            self._active = a
            self._up = a and self.name != "wlan-down"
        return self._active
    def isconnected(self):
        return self._up
    def connect(self, ssid, pwd):
        CALLS.append(("connect", ssid, pwd))
    def ifconfig(self, c=None):
        if c is not None:
            self._cfg = tuple(c)
            CALLS.append(("ifconfig", self.name, tuple(c)))
        return self._cfg

def WLAN(i):
    return _If("wlan")

def LAN(**kw):
    x = _If("lan", **kw)
    if kw.get("phy_addr") == 99:
        x.active = lambda a=None: False
    return x
