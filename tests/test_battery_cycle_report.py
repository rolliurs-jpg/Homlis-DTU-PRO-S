import unittest
from battery_monitor import first_daily_charge_end, discharge_end

def row(t, charge=0, discharge=0, soc=100):
    return {'timestamp':t, 'charge_w':charge, 'discharge_w':discharge,
            'ac_discharge_w':discharge, 'soc_pct':soc}

class BatteryCycleTests(unittest.TestCase):
    def test_first_confirmed_end_kept_after_later_charge(self):
        rows=[row(t,charge=500,soc=99) for t in (0,15,30)]
        rows += [row(t,soc=100) for t in range(45,181,15)]
        rows += [row(t,charge=100,soc=100) for t in range(195,300,15)]
        self.assertEqual(first_daily_charge_end(rows,0,300),45)
    def test_partial_charge_end_is_not_forced_to_100(self):
        rows=[row(t,charge=200,soc=67) for t in (0,15,30)]
        rows += [row(t,soc=67) for t in range(45,181,15)]
        end=first_daily_charge_end(rows,0,180)
        self.assertEqual(end,45)
        self.assertEqual(next(r['soc_pct'] for r in rows if r['timestamp']==end),67)
    def test_interruption_does_not_invent_end(self):
        rows=[row(0,charge=100),row(15,charge=100)] + [row(t) for t in range(90,226,15)]
        self.assertIsNone(first_daily_charge_end(rows,0,225))
    def test_charge_pause_under_two_minutes_is_not_end(self):
        rows=[row(0,charge=100)] + [row(t) for t in range(15,120,15)] + [row(120,charge=100)]
        self.assertIsNone(first_daily_charge_end(rows,0,120))
    def test_discharge_stop_can_be_confirmed_after_recharge(self):
        rows=[row(t,discharge=50,soc=99) for t in range(0,61,15)]
        rows += [row(t,charge=300,soc=98) for t in range(75,211,15)]
        self.assertEqual(discharge_end(rows,0,210),60)

if __name__ == '__main__': unittest.main()
