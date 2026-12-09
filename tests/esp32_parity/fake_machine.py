"""Faux module `machine` pour tester le HAL ESP32 sous MicroPython unix (sans carte)."""
import math

class Pin:
    OUT = 1
    IN = 0
    PULL_UP = 2
    IRQ_FALLING = 2
    IRQ_RISING = 1
    registry = {}
    def __init__(self, gpio, mode=-1, pull=None, value=None):
        self.gpio = gpio
        self.mode = mode
        self.pull = pull
        self.level = 1 if mode == Pin.IN else (1 if value is None else value)
        if value is not None:
            self.level = value
        Pin.registry[gpio] = self
    def irq(self, trigger=0, handler=None):
        self._irq = handler
    def fire(self):
        """Simule un front descendant."""
        self.level = 0
        if getattr(self, '_irq', None):
            self._irq(self)
        self.level = 1
    def value(self, v=None):
        if v is None:
            return self.level
        self.level = 1 if v else 0

class WDT:
    def __init__(self, timeout=5000):
        self.timeout = timeout
        self.feeds = 0
    def feed(self):
        self.feeds += 1

class I2C:
    """Simule 3 ADS1115 (0x48..0x4A) alimentés par des diviseurs NTC10K / 10 kΩ / 3,3 V."""
    temps = {}          # (addr, canal) -> °C
    def __init__(self, bus=0, sda=None, scl=None, freq=100000):
        self.cfg = {}
    @staticmethod
    def _volt(tc, r_ref=10000.0, vcc=3.3):
        R0, T0, B = 10000.0, 298.15, 3950.0
        rx = R0 * math.exp(B * (1.0 / (tc + 273.15) - 1.0 / T0))
        return vcc * rx / (r_ref + rx)
    def writeto_mem(self, addr, reg, data):
        if reg == 0x01:
            self.cfg[addr] = (data[0] << 8) | data[1]
    def readfrom_mem(self, addr, reg, n):
        if reg == 0x01:
            return bytes([0x80, 0x00])                      # bit OS = conversion terminée
        mux = (self.cfg.get(addr, 0x4000) >> 12) & 0x7
        ch = max(0, mux - 4)
        tc = I2C.temps.get((addr, ch), 20.0)
        raw = int(self._volt(tc) / 4.096 * 32768.0)
        return bytes([(raw >> 8) & 0xFF, raw & 0xFF])

def reset():
    """Simule le redémarrage de la carte : le processus s'arrête (un superviseur le relance dans les tests)."""
    import sys
    sys.exit(0)


class SPI:
    def __init__(self, bus, **kw):
        self.bus, self.kw = bus, kw
