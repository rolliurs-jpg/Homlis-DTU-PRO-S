import unittest
from datetime import datetime
import surplus_controller as module


class CabanonPriorityTest(unittest.TestCase):
    def setUp(self):
        class DTU:
            rated_w = 2000
            last_command = None
        self.controller = module.SurplusController(None, None, enabled=True, rated_w=1000, dtu=DTU())
        self.controller.full = True

    def sample(self, time, grid=0, proxy_power=60, dtu_age=0):
        return {'timestamp': time, 'grid_w': grid,
                'battery': {'timestamp': time, 'soc_pct': 99, 'ac_charge_w': 0, 'ac_discharge_w': 0},
                'proxy': {'timestamp': time, 'state': 'online', 'power_w': proxy_power, 'limit_pct': 7},
                'dtu': {'timestamp': time-dtu_age, 'state': 'online', 'power_w': 310,
                        'limit_pct': 59, 'port_limits_pct': [59]*4}}

    def at(self, hour):
        return datetime(2026, 12, 21, hour, 0).timestamp()

    def test_afternoon_rebalances_equivalent_nominal_ceiling(self):
        t = self.at(15)
        r = self.controller.evaluate(self.sample(t), t)
        self.assertEqual((r['hms1000_limit_pct'], r['dtu_limit_pct']), (11, 57))
        self.assertIn('priorité', r['reason'])
        later = t + 30
        r = self.controller.evaluate(self.sample(later), later)
        self.assertEqual((r['hms1000_limit_pct'], r['dtu_limit_pct']), (7, 59))

    def test_morning_does_not_rebalance(self):
        t = self.at(11)
        r = self.controller.evaluate(self.sample(t), t)
        self.assertEqual((r['hms1000_limit_pct'], r['dtu_limit_pct']), (7, 59))

    def test_no_rebalance_if_export_or_cabanon_cannot_produce(self):
        t = self.at(15)
        for sample in (self.sample(t, grid=-100), self.sample(t, proxy_power=5), self.sample(t, dtu_age=100)):
            r = self.controller.evaluate(sample, t)
            self.assertNotIn('priorité progressive', r['reason'])

    def test_missing_data_or_unconfirmed_dtu_holds_commands(self):
        t = self.at(15)
        self.assertTrue(self.controller.evaluate({}, t)['write_hold'])
        self.controller.dtu.last_command = 55
        r = self.controller.evaluate(self.sample(t), t)
        self.assertTrue(r['write_hold'])
        self.assertIsNone(r['hms1000_limit_pct'])

if __name__ == '__main__':
    unittest.main()
