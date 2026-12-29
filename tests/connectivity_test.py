"""Tests for internet connectivity monitoring and the offline write guards.

Run: python -m unittest tests.connectivity_test -v
"""
import gc
import threading
import time
import tkinter
import unittest
from unittest import mock

from src.utils import connectivity
from src.utils.connectivity import ConnectivityMonitor


class MonitorStateTest(unittest.TestCase):
    def test_starts_online_and_needs_threshold_failures(self):
        m = ConnectivityMonitor(probe=lambda: True, fail_threshold=2)
        self.assertTrue(m.is_online())
        m.record_probe(False)
        self.assertTrue(m.is_online())
        m.record_probe(False)
        self.assertFalse(m.is_online())

    def test_single_success_restores_online_and_resets_failures(self):
        m = ConnectivityMonitor(probe=lambda: True, fail_threshold=2)
        m.record_probe(False)
        m.record_probe(True)
        m.record_probe(False)
        self.assertTrue(m.is_online())  # failures were reset by the success
        m.record_probe(False)
        self.assertFalse(m.is_online())
        m.record_probe(True)
        self.assertTrue(m.is_online())

    def test_listeners_notified_once_per_transition_on_drain(self):
        m = ConnectivityMonitor(probe=lambda: True, fail_threshold=1)
        seen = []
        m.subscribe(seen.append)
        m.record_probe(False)
        m.record_probe(False)
        m.record_probe(True)
        self.assertEqual(seen, [])  # nothing delivered before drain
        m.drain()
        self.assertEqual(seen, [False, True])

    def test_failing_listener_does_not_break_others(self):
        m = ConnectivityMonitor(probe=lambda: True, fail_threshold=1)
        seen = []
        m.subscribe(lambda s: 1 / 0)
        m.subscribe(seen.append)
        m.record_probe(False)
        m.drain()
        self.assertEqual(seen, [False])

    def test_background_thread_detects_offline_without_calling_listeners(self):
        calls = []
        m = ConnectivityMonitor(probe=lambda: False, interval=0.01, fail_threshold=2)
        m.subscribe(lambda s: calls.append(threading.current_thread().name))
        m.start()
        try:
            deadline = time.time() + 2
            while m.is_online() and time.time() < deadline:
                time.sleep(0.01)
            self.assertFalse(m.is_online())
            self.assertEqual(calls, [])  # listeners only run in drain()
        finally:
            m.stop()

    def test_probe_exception_counts_as_failure(self):
        def boom():
            raise RuntimeError("x")
        m = ConnectivityMonitor(probe=boom, interval=0.01, fail_threshold=1)
        m.start()
        try:
            deadline = time.time() + 2
            while m.is_online() and time.time() < deadline:
                time.sleep(0.01)
            self.assertFalse(m.is_online())
        finally:
            m.stop()


class DefaultProbeTest(unittest.TestCase):
    def test_true_if_any_target_reachable(self):
        def fake(addr, timeout=None):
            if addr[0] == connectivity.PROBE_TARGETS[1][0]:
                return mock.MagicMock()
            raise OSError()
        with mock.patch.object(connectivity.socket, "create_connection", side_effect=fake):
            self.assertTrue(connectivity.default_probe())

    def test_false_if_all_targets_fail(self):
        with mock.patch.object(connectivity.socket, "create_connection", side_effect=OSError()):
            self.assertFalse(connectivity.default_probe())

    def test_probes_run_in_parallel(self):
        def slow_fail(addr, timeout=None):
            time.sleep(0.5)
            raise OSError()
        with mock.patch.object(connectivity.socket, "create_connection", side_effect=slow_fail):
            start = time.time()
            self.assertFalse(connectivity.default_probe())
            self.assertLess(time.time() - start, 0.5 * len(connectivity.PROBE_TARGETS) - 0.2)


class OfflineGuardTest(unittest.TestCase):
    def setUp(self):
        self._saved = connectivity.monitor._online

    def tearDown(self):
        connectivity.monitor._online = self._saved

    def test_require_online_passes_when_online(self):
        connectivity.monitor._online = True
        with mock.patch.object(connectivity.tkinter.messagebox, "showwarning") as warn:
            self.assertTrue(connectivity.require_online())
            warn.assert_not_called()

    def test_require_online_warns_when_offline(self):
        connectivity.monitor._online = False
        with mock.patch.object(connectivity.tkinter.messagebox, "showwarning") as warn:
            self.assertFalse(connectivity.require_online())
            warn.assert_called_once()

    def test_online_write_decorator(self):
        @connectivity.online_write(False)
        def w_bool():
            return True

        @connectivity.online_write("tuple")
        def w_tuple():
            return True, "ok"

        connectivity.monitor._online = True
        self.assertTrue(w_bool())
        self.assertEqual(w_tuple(), (True, "ok"))
        connectivity.monitor._online = False
        self.assertIs(w_bool(), False)
        ok, msg = w_tuple()
        self.assertFalse(ok)
        self.assertEqual(msg, connectivity.OFFLINE_DB_MESSAGE)

    def test_database_write_functions_blocked_offline(self):
        from src.data import database_service as dbs
        connectivity.monitor._online = False
        with mock.patch.object(dbs, "get_database_path", side_effect=AssertionError("DB touched")):
            for name, args in [
                ("add_client_to_db", ("1234567890", "n", "a", "b", "al")),
                ("add_supplier_to_db", ("1234567890", "n", "a", "b")),
                ("update_client_in_db", ("1234567890", "n", "a", "b", "al")),
                ("delete_client_from_db", ("1234567890",)),
                ("set_client_extended_fields", ("1234567890",)),
                ("update_supplier_in_db", ("1234567890", "n", "a", "b")),
                ("delete_supplier_from_db", ("1234567890",)),
                ("set_default_supplier", ("1234567890",)),
                ("delete_offer_from_db", ("x.docx",)),
                ("save_wz_to_db", (1, "x.docx")),
                ("delete_wz", (1,)),
                ("delete_wz_by_file_path", ("x.docx",)),
            ]:
                with self.subTest(name):
                    ok, _msg = getattr(dbs, name)(*args)
                    self.assertFalse(ok)
            for name, args in [
                ("save_offer_to_db", (1, "x.docx")),
                ("update_offer_context_in_db", ("x.docx", {})),
                ("update_wz_context_in_db", ("x.docx", {})),
            ]:
                with self.subTest(name):
                    self.assertIs(getattr(dbs, name)(*args), False)


class OfflineNotifierTest(unittest.TestCase):
    def setUp(self):
        gc.collect()  # finalize stale Tk objects in this thread
        try:
            self.root = tkinter.Tk()
        except tkinter.TclError as e:
            self.skipTest(f"Tk unavailable: {e}")
        self.root.withdraw()

    def tearDown(self):
        self.root.destroy()

    def test_banner_and_single_popup_on_loss_then_hidden_on_restore(self):
        from src.ui.components.offline_notifier import OfflineNotifier
        m = ConnectivityMonitor(probe=lambda: True, fail_threshold=1)
        content = tkinter.Frame(self.root)
        content.pack(fill="both", expand=True)
        notifier = OfflineNotifier(self.root, m)
        with mock.patch("src.ui.components.offline_notifier.tkinter.messagebox.showwarning") as warn:
            m.record_probe(False)
            m.record_probe(False)
            m.drain()
            warn.assert_called_once()
            self.assertTrue(notifier.banner.winfo_manager())
            slaves = self.root.pack_slaves()
            self.assertIs(slaves[0], notifier.banner)  # banner above the content
            m.record_probe(True)
            m.drain()
            self.assertFalse(notifier.banner.winfo_manager())
            warn.assert_called_once()


if __name__ == "__main__":
    unittest.main()
