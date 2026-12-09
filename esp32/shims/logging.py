"""Shim `logging` minimal pour MicroPython."""
DEBUG, INFO, WARNING, ERROR = 10, 20, 30, 40
_level = INFO

def basicConfig(level=INFO, **kw):
    global _level
    _level = level

class _Logger:
    def __init__(self, name):
        self.name = name
    def _p(self, lvl, tag, msg, *a):
        if lvl >= _level:
            try:
                msg = msg % a if a else msg
            except Exception:
                pass
            print("[%s] %s: %s" % (tag, self.name, msg))
    def debug(self, m, *a): self._p(DEBUG, "D", m, *a)
    def info(self, m, *a): self._p(INFO, "I", m, *a)
    def warning(self, m, *a): self._p(WARNING, "W", m, *a)
    warn = warning
    def error(self, m, *a): self._p(ERROR, "E", m, *a)
    def exception(self, m, *a): self._p(ERROR, "E", m, *a)
    def setLevel(self, lvl): pass

_loggers = {}
def getLogger(name=""):
    if name not in _loggers:
        _loggers[name] = _Logger(name)
    return _loggers[name]
