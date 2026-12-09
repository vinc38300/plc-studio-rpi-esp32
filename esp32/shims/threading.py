"""Shim `threading` minimal pour MicroPython (le moteur utilise Lock et Thread)."""
import _thread

class Lock:
    def __init__(self):
        self._l = _thread.allocate_lock()
    def acquire(self, *a, **k):
        return self._l.acquire(*a)
    def release(self):
        self._l.release()
    def locked(self):
        return self._l.locked()
    def __enter__(self):
        self._l.acquire()
        return self
    def __exit__(self, *a):
        self._l.release()

RLock = Lock

class Thread:
    def __init__(self, target=None, args=(), kwargs=None, daemon=None, name=None):
        self._target = target
        self._args = args
        self._kwargs = kwargs or {}
        self.daemon = daemon
        self._alive = False
    def start(self):
        self._alive = True
        def _run():
            try:
                self._target(*self._args, **self._kwargs)
            finally:
                self._alive = False
        _thread.start_new_thread(_run, ())
    def is_alive(self):
        return self._alive
    def join(self, timeout=None):
        import time
        t0 = time.ticks_ms()
        while self._alive:
            if timeout is not None and time.ticks_diff(time.ticks_ms(), t0) > timeout * 1000:
                break
            time.sleep_ms(10)
