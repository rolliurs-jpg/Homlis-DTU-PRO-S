import json
import threading
import time
import unittest
from datetime import datetime
from unittest.mock import Mock
from urllib.request import urlopen

from dashboard_data import DashboardData
from mobile_dashboard import MobileDashboard


class AnnualCacheTests(unittest.TestCase):
    def test_summary_endpoint_keeps_full_report_unchanged(self):
        service = Mock()
        service.annual_snapshot.return_value = {'pending': True, 'refreshing': True}
        service.report.return_value = {'period': 'year', 'history': [{'production_w': 100}]}
        server = MobileDashboard(host='127.0.0.1')
        server.port = 0
        server.data_service = service
        self.assertTrue(server.start())
        try:
            base = f'http://127.0.0.1:{server._server.server_address[1]}'
            with urlopen(base+'/api/report?period=year&summary=1', timeout=3) as response:
                self.assertTrue(json.load(response)['pending'])
            with urlopen(base+'/api/report?period=year', timeout=3) as response:
                self.assertEqual(len(json.load(response)['history']), 1)
            service.report.assert_called_once_with('year')
        finally:
            server.stop()

    def test_background_result_and_stale_cache(self):
        started, release = threading.Event(), threading.Event()
        calls = []
        service = DashboardData('/tmp', {}, Mock())
        def calculate(period, now):
            calls.append(period)
            if len(calls) == 1:
                started.set()
                release.wait(3)
            return {'to_time': now.isoformat(), 'updated_at': now.isoformat(),
                    'annual_real_readings': {'battery_charge_kwh': len(calls)},
                    'history': [{'production_w': 100}]}
        service._report = calculate
        try:
            service.start_annual_worker()
            self.assertTrue(started.wait(2))
            self.assertTrue(service.annual_snapshot()['pending'])
            release.set()
            deadline = time.monotonic()+2
            while (service.annual_snapshot()['pending'] or service.annual_snapshot()['refreshing']) and time.monotonic() < deadline:
                time.sleep(0.01)
            fresh = service.annual_snapshot()
            self.assertNotIn('history', fresh)
            fresh['annual_real_readings']['battery_charge_kwh'] = 999
            self.assertEqual(service.annual_snapshot()['annual_real_readings']['battery_charge_kwh'], 1)
            with service._annual_lock:
                service._annual_cache_time = time.monotonic()-61
            before = time.monotonic()
            old = service.annual_snapshot()
            self.assertLess(time.monotonic()-before, 0.5)
            self.assertTrue(old['stale'])
            self.assertEqual(old['annual_real_readings']['battery_charge_kwh'], 1)
            deadline = time.monotonic()+2
            while len(calls) < 2 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(len(calls), 2)
        finally:
            release.set()
            service.stop_annual_worker()
            service._annual_worker.join(timeout=3)

    def test_failure_is_reported_without_inventing_values(self):
        service = DashboardData('/tmp', {}, Mock())
        service._report = Mock(side_effect=OSError('unavailable'))
        try:
            service.start_annual_worker()
            deadline = time.monotonic()+2
            while not service.annual_snapshot()['refresh_failed'] and time.monotonic() < deadline:
                time.sleep(0.01)
            result = service.annual_snapshot()
            self.assertTrue(result['pending'])
            self.assertTrue(result['refresh_failed'])
            self.assertNotIn('annual_real_readings', result)
        finally:
            service.stop_annual_worker()
            service._annual_worker.join(timeout=3)
