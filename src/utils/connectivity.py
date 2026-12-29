"""
Internet connectivity monitoring.

The application database lives in a cloud-synced folder, so every write needs
a working internet connection. A background thread probes connectivity; the
Tk thread consumes state changes through a queue (worker threads never touch Tk).
"""
import functools
import logging
import queue
import socket
import threading
import tkinter.messagebox

_log = logging.getLogger("connectivity")

# Several independent endpoints; offline only when every one of them fails.
PROBE_TARGETS = (("1.1.1.1", 443), ("8.8.8.8", 443), ("www.microsoft.com", 443))
PROBE_TIMEOUT = 3.0
POLL_INTERVAL = 5.0
FAIL_THRESHOLD = 2  # consecutive failed probes before declaring offline
UI_POLL_MS = 500

OFFLINE_TITLE = "Brak połączenia z internetem"
OFFLINE_ACTION_MESSAGE = (
    "Nie można wykonać tej operacji, ponieważ brak połączenia z internetem.\n\n"
    "Zmiany nie zostaną zapisane. Przywróć połączenie i spróbuj ponownie."
)
OFFLINE_LOST_MESSAGE = (
    "Utracono połączenie z internetem.\n\n"
    "Cokolwiek zrobisz, nie zostanie to zapisane, dopóki połączenie nie wróci."
)
OFFLINE_DB_MESSAGE = "Brak połączenia z internetem - zmiany nie mogą zostać zapisane."


def default_probe() -> bool:
    """Return True if at least one probe target accepts a TCP connection."""
    for host, port in PROBE_TARGETS:
        try:
            with socket.create_connection((host, port), timeout=PROBE_TIMEOUT):
                return True
        except OSError:
            continue
    return False


class ConnectivityMonitor:
    """Tracks internet availability; state changes are delivered on the Tk thread."""

    def __init__(self, probe=default_probe, interval=POLL_INTERVAL, fail_threshold=FAIL_THRESHOLD):
        self._probe = probe
        self._interval = interval
        self._fail_threshold = max(1, fail_threshold)
        self._online = True  # optimistic until proven otherwise
        self._failures = 0
        self._events = queue.Queue()
        self._listeners = []
        self._stop = threading.Event()
        self._thread = None
        self._root = None
        self._after_id = None

    # State ------------------------------------------------------------
    def is_online(self) -> bool:
        return self._online

    def record_probe(self, success: bool):
        """Feed one probe result into the state machine (hysteresis)."""
        if success:
            self._failures = 0
            if not self._online:
                self._online = True
                self._events.put(True)
        else:
            self._failures += 1
            if self._online and self._failures >= self._fail_threshold:
                self._online = False
                self._events.put(False)

    # Listeners (called on the Tk thread via drain) --------------------
    def subscribe(self, callback):
        """callback(is_online: bool); invoked on the Tk thread."""
        if callback not in self._listeners:
            self._listeners.append(callback)

    def unsubscribe(self, callback):
        if callback in self._listeners:
            self._listeners.remove(callback)

    def drain(self):
        """Deliver pending state changes to listeners. Must run on the Tk thread."""
        while True:
            try:
                state = self._events.get_nowait()
            except queue.Empty:
                return
            _log.info("Internet connectivity changed: %s", "online" if state else "offline")
            for cb in list(self._listeners):
                try:
                    cb(state)
                except Exception:
                    _log.exception("Connectivity listener failed")

    # Lifecycle ---------------------------------------------------------
    def start(self, root=None):
        """Start background probing; with a Tk root, also start UI-side draining."""
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="connectivity-monitor", daemon=True)
            self._thread.start()
        if root is not None:
            self._root = root
            self._schedule_drain()

    def stop(self):
        self._stop.set()
        if self._root is not None and self._after_id is not None:
            try:
                self._root.after_cancel(self._after_id)
            except Exception:
                pass
        self._after_id = None

    def _run(self):
        while not self._stop.is_set():
            try:
                ok = bool(self._probe())
            except Exception:
                ok = False
            self.record_probe(ok)
            self._stop.wait(self._interval)

    def _schedule_drain(self):
        def _tick():
            self.drain()
            try:
                self._after_id = self._root.after(UI_POLL_MS, _tick)
            except Exception:
                self._after_id = None
        self._after_id = self._root.after(UI_POLL_MS, _tick)


monitor = ConnectivityMonitor()


def is_online() -> bool:
    return monitor.is_online()


def require_online(parent=None) -> bool:
    """Return True when online; otherwise show the 'no internet' popup and return False."""
    if monitor.is_online():
        return True
    try:
        tkinter.messagebox.showwarning(OFFLINE_TITLE, OFFLINE_ACTION_MESSAGE, parent=parent)
    except Exception:
        _log.exception("Could not show offline popup")
    return False


def online_write(failure):
    """Decorator for database write functions: skip the write while offline.

    `failure` is the value returned when offline: False for bool-returning
    functions or "tuple" for functions returning (success, message).
    """
    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            if not monitor.is_online():
                _log.warning("%s blocked: no internet connection", func.__name__)
                return (False, OFFLINE_DB_MESSAGE) if failure == "tuple" else failure
            return func(*args, **kwargs)
        return wrapper
    return decorator
