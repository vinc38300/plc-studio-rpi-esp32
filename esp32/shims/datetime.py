"""Shim `datetime` minimal pour MicroPython : datetime.now() en heure locale.
Fuseau : décalage standard + règle d'heure d'été européenne (dernier dimanche de mars -> octobre, 01:00 UTC).
Réglable : datetime.TZ_STD_HOURS (1 = Europe/Paris), datetime.TZ_EU_DST (True/False)."""
import time

TZ_STD_HOURS = 1
TZ_EU_DST = True

def _last_sunday(y, m):
    """Jour du mois du dernier dimanche (mois de 31 jours : mars, octobre). Indépendant de l'époque du port."""
    wd = time.gmtime(time.mktime((y, m, 31, 0, 0, 0, 0, 0)))[6]      # 0 = lundi ... 6 = dimanche
    return 31 - ((wd + 1) % 7)

def _dst_active_utc(t_utc):
    y = time.gmtime(t_utc)[0]
    start = time.mktime((y, 3, _last_sunday(y, 3), 1, 0, 0, 0, 0))     # 01:00 UTC
    end = time.mktime((y, 10, _last_sunday(y, 10), 1, 0, 0, 0, 0))
    return start <= t_utc < end

def _offset(t_utc):
    off = TZ_STD_HOURS * 3600
    if TZ_EU_DST and _dst_active_utc(t_utc):
        off += 3600
    return off

class datetime:
    def __init__(self, tm):
        (self.year, self.month, self.day, self.hour,
         self.minute, self.second, self._wd, self._yd) = tm[:8]
    @classmethod
    def now(cls):
        t = time.time()
        return cls(time.gmtime(t + _offset(t)))
    def weekday(self):
        return self._wd                                 # 0 = lundi (comme CPython)
    def strftime(self, fmt):
        out = fmt
        for k, v in (("%Y", "%04d" % self.year), ("%m", "%02d" % self.month), ("%d", "%02d" % self.day),
                     ("%H", "%02d" % self.hour), ("%M", "%02d" % self.minute), ("%S", "%02d" % self.second)):
            out = out.replace(k, v)
        return out
