import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from dashboard_data import integrate
from smart_grid_history import SmartGridHistory


class SmartGridHistoryTests(unittest.TestCase):
    def test_source_transition_and_missing_reading_survive_reload(self):
        now = datetime(2026, 12, 21, 14, 0)
        with tempfile.TemporaryDirectory() as directory:
            history = SmartGridHistory(directory, 'meter')
            with patch('smart_grid_history.read_grid', return_value={'grid_w': -25}):
                history.record(now)
            with patch('smart_grid_history.read_grid', side_effect=OSError):
                history.record(now + timedelta(seconds=30))
            history = SmartGridHistory(directory, 'meter')
            self.assertEqual(history.at(now - timedelta(seconds=30)), (False, None))
            self.assertEqual(history.at(now), (True, -25))
            self.assertEqual(history.at(now + timedelta(seconds=30)), (True, None))

    def test_no_interpolation_between_different_meters(self):
        points = [{'stamp': 0, 'export_w': 100, 'grid_source': 'Shelly Pro EM'},
                  {'stamp': 30, 'export_w': 25, 'grid_source': 'Smart Meter Zendure'}]
        self.assertEqual(integrate(points, 'export_w', 0, 30), (None, 0.0))


if __name__ == '__main__':
    unittest.main()
