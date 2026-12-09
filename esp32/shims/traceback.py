"""Shim `traceback` pour MicroPython."""
import sys
try:
    import io
except ImportError:
    io = None

def format_exc():
    if io is None:
        return "exception"
    buf = io.StringIO()
    try:
        sys.print_exception(sys.exc_info()[1], buf)
    except Exception:
        return "exception"
    return buf.getvalue()
