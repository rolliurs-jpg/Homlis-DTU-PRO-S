import unittest
import threading
import time
from mobile_dashboard import MobileDashboard

class MobileBatteryTests(unittest.TestCase):
    def test_expired_cache_requests_one_background_refresh(self):
        started, release = threading.Event(), threading.Event()
        calls = []
        server = MobileDashboard()
        def report():
            calls.append(1)
            if len(calls) == 2:
                started.set()
                release.wait(3)
            return [dict(date=f'day-{len(calls)}', full_at=None, end_at=None)]
        server.battery_report = report
        try:
            server._start_battery_worker()
            deadline = time.monotonic()+2
            while (server.get_battery_report()['pending'] or server.get_battery_report()['refreshing']) and time.monotonic() < deadline:
                time.sleep(0.01)
            with server._battery_lock:
                server._battery_cache_time = time.monotonic()-61
            old = server.get_battery_report()
            self.assertEqual(old['days'][0]['date'], 'day-1')
            self.assertTrue(started.wait(2))
            for _ in range(5):
                self.assertEqual(server.get_battery_report()['days'][0]['date'], 'day-1')
            self.assertEqual(len(calls), 2)
            release.set()
            deadline = time.monotonic()+2
            while server.get_battery_report()['refreshing'] and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(server.get_battery_report()['days'][0]['date'], 'day-2')
        finally:
            release.set()
            server._battery_stop.set()
            server._battery_wakeup.set()
            server._battery_worker.join(timeout=3)

    def test_background_refresh_serves_last_report_without_blocking(self):
        started, release = threading.Event(), threading.Event()
        server = MobileDashboard()
        server._battery_cache = {'days': [{'date': '2026-12-08'}], 'updated_at': '2026-12-08T10:00:00'}
        server._battery_cache_time = time.monotonic() - 61
        def report():
            started.set()
            if not release.wait(3):
                raise TimeoutError('test')
            return [dict(date='2026-12-09', full_at=None, end_at=None)]
        server.battery_report = report
        try:
            server._start_battery_worker()
            self.assertTrue(started.wait(2))
            before = time.monotonic()
            cached = server.get_battery_report()
            self.assertLess(time.monotonic() - before, 0.5)
            self.assertEqual(cached['days'][0]['date'], '2026-12-08')
            self.assertTrue(cached['refreshing'])
            self.assertTrue(cached['stale'])
            cached['days'].clear()
            self.assertEqual(len(server.get_battery_report()['days']), 1)
            release.set()
            deadline = time.monotonic()+2
            while server.get_battery_report()['refreshing'] and time.monotonic() < deadline:
                time.sleep(0.01)
            refreshed = server.get_battery_report()
            self.assertEqual(refreshed['days'][0]['date'], '2026-12-09')
            self.assertFalse(refreshed['stale'])
        finally:
            release.set()
            server._battery_stop.set()
            server._battery_wakeup.set()
            server._battery_worker.join(timeout=3)

    def test_first_calculation_reports_pending_and_failures_are_visible(self):
        started, release = threading.Event(), threading.Event()
        server = MobileDashboard()
        def fail():
            started.set()
            release.wait(3)
            raise OSError('history unavailable')
        server.battery_report = fail
        try:
            server._start_battery_worker()
            self.assertTrue(started.wait(2))
            pending = server.get_battery_report()
            self.assertTrue(pending['pending'])
            self.assertTrue(pending['refreshing'])
            self.assertIsNone(pending['updated_at'])
            release.set()
            deadline = time.monotonic()+2
            while server.get_battery_report()['refreshing'] and time.monotonic() < deadline:
                time.sleep(0.01)
            failed = server.get_battery_report()
            self.assertTrue(failed['pending'])
            self.assertTrue(failed['refresh_failed'])
        finally:
            release.set()
            server._battery_stop.set()
            server._battery_wakeup.set()
            server._battery_worker.join(timeout=3)

    def test_cached_report_retains_missing_and_zero_and_local_times(self):
        calls = []
        server = MobileDashboard()
        def report():
            calls.append(1)
            return [dict(date='2026-09-22', full_at=None, end_at=None, export_kwh=None),
                    dict(date='2026-09-21', full_at=1789987125, end_at=None, export_kwh=0)]
        server.battery_report = report
        first = server.get_battery_report()
        self.assertIsNone(first['days'][0]['full_time'])
        self.assertIsNone(first['days'][0]['export_kwh'])
        self.assertEqual(first['days'][1]['export_kwh'], 0)
        self.assertRegex(first['days'][1]['full_time'], r'^\d{2}:\d{2}:\d{2}$')
        first['days'].clear()
        self.assertEqual(len(server.get_battery_report()['days']), 2)
        self.assertEqual(len(calls), 1)

    def test_no_provider_and_failure_do_not_become_fake_values(self):
        server = MobileDashboard()
        self.assertEqual(server.get_battery_report()['days'], [])
        server._battery_cache = None
        def fail():
            raise OSError('unreadable')
        server.battery_report = fail
        with self.assertRaises(OSError):
            server.get_battery_report()
