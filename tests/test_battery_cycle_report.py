import unittest
from battery_monitor import daily_charge_end_confirmed, discharge_end

def row(t, charge=0, discharge=0, soc=100):
    return {'timestamp':t, 'charge_w':charge, 'discharge_w':discharge,
            'ac_discharge_w':discharge, 'soc_pct':soc}

class BatteryCycleTests(unittest.TestCase):
    def test_first_confirmed_end_kept_after_later_charge(self):
        rows=[row(t,charge=500,soc=99) for t in range(0,136,15)]
        rows += [row(t,soc=100) for t in range(150,286,15)]
        rows += [row(t,charge=100,soc=100) for t in range(300,405,15)]
        self.assertEqual(daily_charge_end_confirmed(rows,0,405),150)
    def test_latest_sustained_charge_replaces_previous_end(self):
        rows=[row(t,charge=500,soc=99) for t in range(0,136,15)]
        rows += [row(t,soc=100) for t in range(150,286,15)]
        rows += [row(t,charge=100,soc=100) for t in range(300,436,15)]
        rows += [row(t,soc=100) for t in range(450,586,15)]
        self.assertEqual(daily_charge_end_confirmed(rows,0,585),450)
    def test_partial_charge_end_is_not_forced_to_100(self):
        rows=[row(t,charge=200,soc=67) for t in range(0,136,15)]
        rows += [row(t,soc=67) for t in range(150,286,15)]
        end=daily_charge_end_confirmed(rows,0,285)
        self.assertEqual(end,150)
        self.assertEqual(next(r['soc_pct'] for r in rows if r['timestamp']==end),67)
    def test_interruption_does_not_invent_end(self):
        rows=[row(0,charge=100),row(15,charge=100)] + [row(t) for t in range(90,226,15)]
        self.assertIsNone(daily_charge_end_confirmed(rows,0,225))
    def test_one_missing_row_between_close_valid_readings_preserves_end(self):
        rows=[row(t,charge=200,soc=99) for t in range(0,136,15)]
        rows += [row(t,soc=100) for t in range(150,301,15)]
        rows[12]['charge_w'] = None
        self.assertEqual(daily_charge_end_confirmed(rows,0,300),150)
    def test_missing_values_across_long_gap_do_not_confirm(self):
        rows=[row(t,charge=200,soc=99) for t in range(0,136,15)]
        rows += [row(150,soc=100), row(165,charge=None), row(225,soc=100)]
        rows += [row(t,soc=100) for t in range(240,376,15)]
        self.assertIsNone(daily_charge_end_confirmed(rows,0,375))
    def test_charge_pause_under_two_minutes_is_not_end(self):
        rows=[row(0,charge=100)] + [row(t) for t in range(15,120,15)] + [row(120,charge=100)]
        self.assertIsNone(daily_charge_end_confirmed(rows,0,120))
    def test_discharge_stop_can_be_confirmed_after_recharge(self):
        rows=[row(t,discharge=50,soc=99) for t in range(0,61,15)]
        rows += [row(t,charge=300,soc=98) for t in range(75,211,15)]
        self.assertEqual(discharge_end(rows,0,210),60)

if __name__ == '__main__': unittest.main()
