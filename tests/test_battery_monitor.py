import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from battery_monitor import parse_zendure, household, energy_totals, BatteryMonitor, full_charge_days, battery_cycle, cycle_values, discharge_end, charge_end


class BatteryTests(unittest.TestCase):
    def payload(self):
        return {'product': 'solarFlow2400AC', 'properties': {
            'ts': 1000, 'dataReady': 1, 'electricLevel': 73, 'outputPackPower': 816,
            'packInputPower': 0, 'gridInputPower': 816, 'outputHomePower': 0, 'packNum': 2}}

    def test_observed_charge_fields_not_reversed(self):
        row = parse_zendure(self.payload(), 1001)
        self.assertEqual(row['charge_w'], 816)
        self.assertEqual(row['discharge_w'], 0)

    def test_stale_missing_wrong_device(self):
        with self.assertRaises(ValueError):
            parse_zendure(self.payload(), 1300)
        data = self.payload()
        del data['properties']['gridInputPower']
        with self.assertRaises(ValueError):
            parse_zendure(data, 1000)
        data = self.payload(); data['product'] = 'smartMeter'
        with self.assertRaises(ValueError):
            parse_zendure(data, 1000)

    def test_home_excludes_battery_charge_and_includes_discharge(self):
        self.assertEqual(household(1600, 800, -114, {'ac_charge_w': 900, 'ac_discharge_w': 0}, True), 1386)
        self.assertEqual(household(0, 0, 50, {'ac_charge_w': 0, 'ac_discharge_w': 500}, True), 550)
        self.assertIsNone(household(1600, None, -1712, {'ac_charge_w': 0, 'ac_discharge_w': 0}, False))
        self.assertIsNone(household(1600, 800, 50, None, True))

    def test_energy_gaps_and_missing_are_not_zero_or_extrapolated(self):
        def row(ts):
            return dict(timestamp=ts, soc_pct=70, charge_w=1000, discharge_w=0, ac_charge_w=1100, ac_discharge_w=0, pv2_w=500)
        result = energy_totals([row(0), row(30), row(600), row(630)], 0, 1000)
        self.assertAlmostEqual(result['charge_kwh'], 1/60)
        self.assertEqual(result['battery_seconds'], 60)
        bad = row(45); bad['charge_w'] = None
        self.assertEqual(energy_totals([row(30), bad], 0, 100)['battery_seconds'], 0)

    def test_restart_history_and_never_use_future_sample(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, 'batterie_production2.csv').write_text('timestamp,soc_pct\n100,73\n', encoding='utf-8')
            monitor = BatteryMonitor(tmp, {})
            self.assertEqual(monitor.at(110)['soc_pct'], 73)
            self.assertEqual(monitor.at(99), {})
            self.assertEqual(monitor.at(146), {})


class FullChargeTests(unittest.TestCase):
    def setUp(self):
        from datetime import datetime
        self.t = datetime(2026, 9, 22, 14).timestamp()

    def test_first_full_clips_interval_and_does_not_reset_at_second_full(self):
        t = self.t
        battery = [dict(timestamp=t-15, soc_pct=99), dict(timestamp=t, soc_pct=100),
                   dict(timestamp=t+15, soc_pct=99), dict(timestamp=t+30, soc_pct=100)]
        grid = [dict(timestamp=t-15, injection_w=0), dict(timestamp=t+15, injection_w=1200)]
        r = full_charge_days(battery, grid, [], t+60)[0]
        self.assertEqual(r['full_at'], t)
        self.assertFalse(r['already_full'])
        self.assertAlmostEqual(r['export_kwh'], 900*15/3600000)
        self.assertEqual(r['coverage_s'], 15)
        self.assertIsNone(r['end_at'])

    def test_missing_is_not_zero_and_gaps_not_bridged(self):
        t = self.t
        battery = [dict(timestamp=t, soc_pct=100)]
        grid = [dict(timestamp=t, injection_w=1000), dict(timestamp=t+600, injection_w=1000)]
        r = full_charge_days(battery, grid, [], t+600)[0]
        self.assertTrue(r['already_full'])
        self.assertIsNone(r['export_kwh'])
        self.assertEqual(r['coverage_s'], 0)
        r = full_charge_days(battery, [dict(timestamp=t, injection_w=0),
                             dict(timestamp=t+30, injection_w=0)], [], t+30)[0]
        self.assertEqual(r['export_kwh'], 0)

    def test_end_requires_all_pv_low_for_30_minutes_and_reopens(self):
        t = self.t
        battery = [dict(timestamp=t, soc_pct=100)]
        pv = [dict(timestamp=t, pv_w=100)] + [dict(timestamp=t+i, pv_w=0) for i in range(60, 1921, 60)]
        r = full_charge_days(battery, [], pv, t+1920)[0]
        self.assertEqual(r['end_at'], t+60)
        pv.append(dict(timestamp=t+1980, pv_w=100))
        self.assertIsNone(full_charge_days(battery, [], pv, t+1980)[0]['end_at'])

    def test_confirmed_solar_end_survives_a_later_measurement_gap(self):
        t = self.t
        battery = [dict(timestamp=t, soc_pct=70)]
        pv = [dict(timestamp=t, pv_w=100)] + [
            dict(timestamp=t+i, pv_w=0) for i in range(60, 1921, 60)]
        # The end was confirmed at t+60.  A later network gap is irrelevant
        # unless production is observed again.
        pv.append(dict(timestamp=t+2400, pv_w=0))
        result = full_charge_days(battery, [], pv, t+2400)[0]
        self.assertEqual(result['end_at'], t+60)

    def test_never_full_and_midnight_boundary(self):
        from datetime import datetime
        t = datetime(2026, 9, 22, 23, 59, 45).timestamp()
        battery = [dict(timestamp=t, soc_pct=100), dict(timestamp=t+30, soc_pct=99)]
        grid = [dict(timestamp=t, injection_w=1000), dict(timestamp=t+30, injection_w=1000)]
        results = full_charge_days(battery, grid, [], t+60)
        self.assertIsNone(results[0]['full_at'])
        self.assertAlmostEqual(results[1]['export_kwh'], 1000*15/3600000)

    def test_daily_solar_end_and_discharge_are_kept_without_full_charge(self):
        t = datetime(2026, 9, 22, 12).timestamp()
        battery = [dict(timestamp=t+i, soc_pct=60, charge_w=0,
                        discharge_w=120 if 120 <= i < 900 else 0,
                        ac_discharge_w=120 if 120 <= i < 900 else 0)
                   for i in range(0, 2401, 15)]
        pv = [dict(timestamp=t, pv_w=300)] + [
            dict(timestamp=t+i, pv_w=0) for i in range(60, 1921, 60)]
        result = full_charge_days(battery, [], pv, t+13*3600)[0]
        self.assertIsNone(result['full_at'])
        self.assertEqual(result['end_at'], t+60)
        self.assertEqual(result['discharge_at'], t+120)
        self.assertEqual(result['discharge_seconds'], 765)
        self.assertFalse(result['cycle_pending'])

    def test_evening_discharge_after_partial_charge_replaces_morning_cycle(self):
        start = datetime(2026, 12, 10, 7, 45).timestamp()
        rows = []
        for offset in range(0, 3601, 15):
            morning = 600 <= offset < 1200
            charge = 1500 <= offset < 2400
            evening = offset >= 2700
            soc = 23 if morning else 21 if charge else 78 if offset < 3300 else 77
            rows.append(dict(timestamp=start+offset, soc_pct=soc,
                             charge_w=400 if charge else 0,
                             discharge_w=300 if morning or evening else 0,
                             ac_discharge_w=300 if morning or evening else 0))
        result = full_charge_days(rows, [], [dict(timestamp=start, pv_w=100)], rows[-1]['timestamp'])[0]
        self.assertIsNone(result['full_at'])
        self.assertEqual(result['charge_start_at'], start + 1500)
        self.assertEqual(result['discharge_at'], start + 2700)
        self.assertEqual(result['discharge_start_soc_pct'], 78)
        self.assertIsNone(result['discharge_end_at'])
        self.assertIsNone(result['recharge_at'])
        self.assertEqual(result['discharge_seconds'], 900)

    def test_partial_charge_clears_previous_discharge_while_new_one_is_being_confirmed(self):
        start = datetime(2026, 12, 28, 8).timestamp()
        rows = []
        for offset in range(0, 3601, 15):
            morning = 300 <= offset < 900
            charge = 1050 <= offset < 2700
            evening = offset >= 2850
            rows.append(dict(timestamp=start+offset,
                             soc_pct=23 if morning else 21 if offset < 1050 else 91,
                             charge_w=400 if charge else 0,
                             discharge_w=300 if morning or evening else 0,
                             ac_discharge_w=300 if morning or evening else 0))
        samples = [r for r in rows if r['timestamp'] <= start + 3150]
        result = full_charge_days(samples, [], [dict(timestamp=start, pv_w=100)], samples[-1]['timestamp'])[0]
        self.assertIsNone(result['discharge_at'])
        self.assertIsNone(result['discharge_start_soc_pct'])
        self.assertIsNone(result['discharge_end_at'])
        self.assertIsNone(result['recharge_at'])
        self.assertEqual(result['discharge_candidate_at'], start + 2850)
        result = full_charge_days(rows, [], [dict(timestamp=start, pv_w=100)], rows[-1]['timestamp'])[0]
        self.assertEqual(result['discharge_at'], start + 2850)
        self.assertEqual(result['discharge_start_soc_pct'], 91)
        self.assertIsNone(result['recharge_at'])

    def test_completed_discharge_remains_visible_after_charge_without_new_discharge(self):
        start = datetime(2026, 12, 28, 15).timestamp()
        rows = []
        for offset in range(0, 3601, 15):
            charge = 300 <= offset < 1200 or 2700 <= offset < 3000
            discharge = 1500 <= offset < 2550
            rows.append(dict(timestamp=start+offset, soc_pct=92 if offset < 2200 else 91,
                             charge_w=200 if charge else 0,
                             discharge_w=250 if discharge else 0,
                             ac_discharge_w=250 if discharge else 0))
        result = full_charge_days(rows, [], [dict(timestamp=start, pv_w=100)], rows[-1]['timestamp'])[0]
        self.assertEqual(result['discharge_at'], start + 1500)
        self.assertEqual(result['discharge_start_soc_pct'], 92)
        self.assertEqual(result['discharge_end_soc_pct'], 91)
        self.assertEqual(result['recharge_at'], start + 2700)
        self.assertGreater(result['discharge_seconds'], 0)

    def test_latest_of_two_discharges_survives_short_recharge(self):
        start = datetime(2026, 12, 28, 8).timestamp()
        rows = []
        for offset in range(0, 9001, 15):
            charge = 1500 <= offset < 5100 or 7500 <= offset < 8100
            discharge = 300 <= offset < 1200 or 5400 <= offset < 7200
            soc = 23 if offset < 1500 else 92 if offset < 6900 else 91
            rows.append(dict(timestamp=start+offset, soc_pct=soc,
                             charge_w=200 if charge else 0,
                             discharge_w=250 if discharge else 0,
                             ac_discharge_w=250 if discharge else 0))
        result = full_charge_days(rows, [], [dict(timestamp=start, pv_w=100)], rows[-1]['timestamp'])[0]
        self.assertEqual(result['discharge_at'], start + 5400)
        self.assertEqual(result['discharge_start_soc_pct'], 92)
        self.assertEqual(result['discharge_end_soc_pct'], 91)
        self.assertEqual(result['recharge_at'], start + 7500)
        self.assertGreater(result['discharge_seconds'], 0)

    def test_soc_at_recorded_start_and_end_of_discharge(self):
        t = datetime(2026, 9, 22, 12).timestamp()
        rows = [dict(timestamp=t+i, soc_pct=80 if i < 450 else 25,
                     charge_w=0, discharge_w=120 if 120 <= i < 900 else 0,
                     ac_discharge_w=120 if 120 <= i < 900 else 0)
                for i in range(0, 1201, 15)]
        result = full_charge_days(rows, [], [dict(timestamp=t, pv_w=300)], t+1200)[0]
        self.assertEqual(result['discharge_start_soc_pct'], 80)
        self.assertEqual(result['discharge_end_soc_pct'], 25)
        for row in rows:
            if row['timestamp'] == result['discharge_end_at']:
                row['soc_pct'] = None
        result = full_charge_days(rows, [], [dict(timestamp=t, pv_w=300)], t+1200)[0]
        self.assertIsNone(result['discharge_end_soc_pct'])

    def test_invalid_epoch_row_does_not_hide_windows_history(self):
        t = self.t
        battery = [dict(timestamp=0, soc_pct=100),
                   dict(timestamp=t, soc_pct=100)]
        report = full_charge_days(battery, [], [], t + 60)
        self.assertEqual(len(report), 1)
        self.assertEqual(report[0]['full_at'], t)


class BatteryCycleTests(unittest.TestCase):
    def test_niveau_charge_correspond_au_releve_exact(self):
        start = datetime(2026, 12, 8, 8, 27).timestamp()
        rows = [dict(timestamp=start+i, soc_pct=21 if i == 0 else 22,
                     charge_w=300, discharge_w=0, ac_discharge_w=0)
                for i in range(0, 181, 15)]
        result = full_charge_days(rows, [], [], start+180)[0]
        self.assertEqual(result['charge_start_soc_pct'], 21)
        rows[0]['soc_pct'] = None
        result = full_charge_days(rows, [], [], start+180)[0]
        self.assertIsNone(result['charge_start_soc_pct'])

    def test_fin_de_charge_du_jour_sans_plein_ni_recharge_apres_decharge(self):
        start = datetime(2026, 12, 7, 8, 28).timestamp()
        rows = [dict(timestamp=start+i, soc_pct=50, charge_w=300 if i <= 600 else 0,
                     discharge_w=0 if i <= 600 else 150,
                     ac_discharge_w=0 if i <= 600 else 150)
                for i in range(0, 1501, 15)]
        report = full_charge_days(rows, [], [dict(timestamp=start, pv_w=100)], start+1500)[0]
        self.assertIsNone(report['full_at'])
        self.assertIsNone(report['recharge_at'])
        self.assertEqual(report['charge_start_at'], start)
        # La fin retenue est le premier relevé sans charge, une fois confirmée.
        self.assertEqual(report['daily_charge_end_at'], start+615)

    def test_fin_charge_du_jour_inconnue_si_arret_non_confirme(self):
        start = datetime(2026, 12, 7, 8, 28).timestamp()
        rows = [dict(timestamp=start+i, soc_pct=50, charge_w=300,
                     discharge_w=0, ac_discharge_w=0) for i in range(0, 301, 15)]
        report = full_charge_days(rows, [], [], start+300)[0]
        self.assertIsNone(report['daily_charge_end_at'])

    def test_charge_du_jour_et_recharge_du_cycle_precedent(self):
        previous = datetime(2026, 12, 6, 20).timestamp()
        morning = datetime(2026, 12, 7, 8, 28).timestamp()
        rows = [dict(timestamp=previous+i, soc_pct=50-i/600, charge_w=0,
                     discharge_w=150, ac_discharge_w=150) for i in range(0, 721, 15)]
        rows += [dict(timestamp=morning+i, soc_pct=21, charge_w=300,
                      discharge_w=0, ac_discharge_w=0) for i in range(0, 301, 15)]
        pv = [dict(timestamp=previous, pv_w=100), dict(timestamp=morning, pv_w=100)]
        report = full_charge_days(rows, [], pv, morning+300)
        by_day = {row['date']: row for row in report}
        self.assertEqual(by_day['2026-12-06']['recharge_at'], morning)
        self.assertEqual(by_day['2026-12-07']['charge_start_at'], morning)
        self.assertTrue(by_day['2026-12-07']['charge_start_already_active'])

    def test_charge_non_confirmee_ou_avec_lacune(self):
        from battery_monitor import daily_charge_start
        t = datetime(2026, 12, 7, 8).timestamp()
        def row(offset):
            return dict(timestamp=t+offset, charge_w=100, discharge_w=0)
        self.assertEqual(daily_charge_start([row(0), row(30), row(90), row(120)]), (None, False))
        self.assertEqual(daily_charge_start([row(i) for i in range(0, 121, 30)]), (t, True))

    def test_discharge_is_reported_even_when_full_was_before_monitoring(self):
        from datetime import datetime
        t = datetime(2026, 9, 23, 18).timestamp()
        rows = [dict(timestamp=t+i, soc_pct=94, charge_w=0,
                     discharge_w=300, ac_discharge_w=300)
                for i in range(0, 721, 15)]
        report = full_charge_days(rows, [], [], t+720)[0]
        self.assertIsNone(report['full_at'])
        self.assertEqual(report['discharge_at'], t)
        self.assertEqual(report['discharge_seconds'], 720)
        self.assertTrue(report['discharge_already_active'])
        self.assertIn('Déjà en cours au premier relevé', cycle_values(report)[4])

    def test_no_solar_discharge_does_not_double_count_midnight(self):
        t = datetime(2026, 9, 23, 23, 50).timestamp()
        rows = [dict(timestamp=t+i, soc_pct=50, charge_w=0,
                     discharge_w=300, ac_discharge_w=300)
                for i in range(0, 1801, 15)]
        report = full_charge_days(rows, [], [], t+1800)
        self.assertEqual(sum(r.get('discharge_seconds') or 0 for r in report), 1800)

    def test_overnight_cycle_pauses_and_first_sustained_recharge(self):
        from datetime import datetime
        t = datetime(2026,9,22,23,50).timestamp()
        rows = []
        for offset in range(0, 1501, 15):
            discharge = 500 if 120 <= offset < 600 or 720 <= offset < 1200 else 0
            charge = 600 if offset >= 1200 else 0
            rows.append(dict(timestamp=t+offset,
                             soc_pct=100-min(offset,1200)/120,
                             charge_w=charge, discharge_w=discharge,
                             ac_discharge_w=discharge))
        r = battery_cycle(rows, t, t+1500)
        self.assertEqual(r['discharge_at'], t+120)
        self.assertEqual(r['recharge_at'], t+1200)
        self.assertEqual(r['discharge_seconds'], 930)
        self.assertFalse(r['cycle_incomplete'])
        report = full_charge_days(rows, [], [], t+1500)
        yesterday = next(x for x in report if x['date']=='2026-09-22')
        self.assertIn('23/09', cycle_values(yesterday)[6])

    def test_ongoing_discharge_is_not_restarted_at_midnight(self):
        from datetime import datetime
        full = datetime(2026, 9, 23, 12, 36).timestamp()
        discharge = datetime(2026, 9, 23, 18, 2).timestamp()
        now = datetime(2026, 9, 24, 7, 50).timestamp()
        rows = [dict(timestamp=full, soc_pct=100, charge_w=0,
                     discharge_w=0, ac_discharge_w=0)]
        # Keep a continuous measurement series across midnight. The SOC drop
        # confirms the real discharge without waiting ten minutes.
        for stamp in range(int(discharge), int(now) + 1, 30):
            elapsed = stamp - discharge
            rows.append(dict(timestamp=stamp,
                             soc_pct=max(35, 99-elapsed/600),
                             charge_w=0, discharge_w=100,
                             ac_discharge_w=100))
        report = full_charge_days(rows, [], [], now)
        previous = next(x for x in report if x['date'] == '2026-09-23')
        current = next(x for x in report if x['date'] == '2026-09-24')
        self.assertTrue(previous['ongoing'])
        self.assertEqual(previous['discharge_at'], discharge)
        self.assertAlmostEqual(previous['discharge_seconds'], now-discharge)
        self.assertFalse(current['ongoing'])
        self.assertIsNone(current['discharge_at'])
        self.assertIsNone(current['discharge_seconds'])

    def test_overnight_stop_stays_with_previous_day_after_idle_reconnect(self):
        start = datetime(2026, 11, 30, 23, 50).timestamp()
        last_discharge = datetime(2026, 12, 1, 2, 14).timestamp()
        reconnect = datetime(2026, 12, 1, 6, 44).timestamp()
        rows = [dict(timestamp=start+i, soc_pct=50, charge_w=0,
                     discharge_w=150, ac_discharge_w=150)
                for i in range(0, int(last_discharge-start)+1, 15)]
        rows += [dict(timestamp=last_discharge+i, soc_pct=20, charge_w=0,
                      discharge_w=0, ac_discharge_w=0)
                 for i in range(15, 196, 15)]
        rows += [dict(timestamp=reconnect+i, soc_pct=20, charge_w=0,
                      discharge_w=0, ac_discharge_w=0)
                 for i in range(0, 181, 15)]
        report = full_charge_days(rows, [], [dict(timestamp=start, pv_w=100)], rows[-1]['timestamp'])
        yesterday = next(day for day in report if day['date'] == '2026-11-30')
        self.assertEqual(yesterday['discharge_end_at'], last_discharge)

    def test_confirmed_discharge_end_is_not_replaced_by_a_later_idle_gap(self):
        start = datetime(2026, 12, 1, 2, 10).timestamp()
        rows = [dict(timestamp=start+i, charge_w=0,
                     discharge_w=150 if i <= 240 else 0,
                     ac_discharge_w=150 if i <= 240 else 0)
                for i in range(0, 436, 15)]
        rows += [dict(timestamp=start+4*3600+i, charge_w=0,
                      discharge_w=0, ac_discharge_w=0)
                 for i in range(0, 181, 15)]
        self.assertEqual(discharge_end(rows, start, rows[-1]['timestamp']), start+240)

    def test_discharge_stop_does_not_invent_an_end_after_a_gap(self):
        start = datetime(2026, 12, 1, 2, 10).timestamp()
        rows = [dict(timestamp=start+i, charge_w=0, discharge_w=150, ac_discharge_w=150)
                for i in range(0, 241, 15)]
        rows += [dict(timestamp=start+4*3600+i, charge_w=0, discharge_w=0, ac_discharge_w=0)
                 for i in range(0, 181, 15)]
        self.assertIsNone(discharge_end(rows, start, rows[-1]['timestamp']))

    def test_new_observed_discharge_and_stop_replaces_prior_end(self):
        start = datetime(2026, 12, 1, 2, 10).timestamp()
        rows = [dict(timestamp=start+i, charge_w=0,
                     discharge_w=150 if i <= 240 or 600 <= i <= 840 else 0,
                     ac_discharge_w=150 if i <= 240 or 600 <= i <= 840 else 0)
                for i in range(0, 1081, 15)]
        self.assertEqual(discharge_end(rows, start, rows[-1]['timestamp']), start+840)

    def test_charge_end_is_confirmed_without_reaching_full(self):
        start = datetime(2026, 12, 5, 10, 6).timestamp()
        rows = [dict(timestamp=start+i, soc_pct=22 + i / 120,
                     charge_w=180 if i <= 600 else 0, discharge_w=0)
                for i in range(0, 781, 15)]
        self.assertEqual(charge_end(rows, start, rows[-1]['timestamp']), start+600)

    def test_daily_summary_keeps_charge_end_without_full(self):
        start = datetime(2026, 12, 5, 10, 6).timestamp()
        rows = []
        for offset in range(0, 1381, 15):
            discharging = offset <= 300
            charging = 315 <= offset <= 915
            rows.append(dict(timestamp=start + offset, soc_pct=22 - min(offset, 300) / 300,
                             charge_w=180 if charging else 0,
                             discharge_w=150 if discharging else 0,
                             ac_discharge_w=150 if discharging else 0))
        report = full_charge_days(rows, [], [dict(timestamp=start, pv_w=300)], rows[-1]['timestamp'])[0]
        self.assertIsNone(report['full_at'])
        self.assertEqual(report['recharge_at'], start + 315)
        self.assertEqual(report['charge_end_at'], start + 915)
        self.assertEqual(report['daily_charge_end_at'], start + 930)

    def test_new_discharge_after_confirmed_recharge_replaces_prior_cycle(self):
        """A new confirmed cycle is shown instead of the earlier discharge."""
        t = datetime(2026, 9, 23, 12).timestamp()
        rows = []
        for offset in range(0, 2 * 3600 + 1, 15):
            # One confirmed pause after one hour, followed by a new discharge
            # which is still active at the last sample.
            discharging = offset < 3600 or offset >= 3900
            rows.append(dict(timestamp=t + offset, soc_pct=80,
                             charge_w=0 if discharging else 200,
                             discharge_w=200 if discharging else 0,
                             ac_discharge_w=200 if discharging else 0))
        report = full_charge_days(rows, [], [dict(timestamp=t, pv_w=300)], t + 7200)
        self.assertIsNone(report[0]['full_at'])
        self.assertEqual(report[0]['discharge_at'], t + 3900)
        self.assertIsNone(report[0]['discharge_end_at'])

    def test_new_discharge_after_recharge_also_updates_a_full_day(self):
        t = datetime(2026, 12, 10, 12).timestamp()
        rows = []
        for offset in range(0, 3601, 15):
            charging = offset < 300 or 1500 <= offset < 1800
            discharging = 600 <= offset < 1200 or offset >= 2100
            rows.append(dict(timestamp=t+offset, soc_pct=100 if offset < 300 else 99,
                             charge_w=200 if charging else 0,
                             discharge_w=150 if discharging else 0,
                             ac_discharge_w=150 if discharging else 0))
        result = full_charge_days(rows, [], [dict(timestamp=t, pv_w=300)], t+3600)[0]
        self.assertIsNotNone(result['full_at'])
        self.assertEqual(result['discharge_at'], t+2100)
        self.assertIsNone(result['discharge_end_at'])

    def test_latest_of_multiple_charge_discharge_cycles_is_selected(self):
        t = datetime(2026, 12, 10, 8).timestamp()
        rows = []
        for offset in range(0, 7201, 15):
            charge = 600 <= offset < 1200 or 3600 <= offset < 4200
            discharge = 1500 <= offset < 3300 or offset >= 4500
            rows.append(dict(timestamp=t+offset, soc_pct=75 if offset < 6000 else 74,
                             charge_w=200 if charge else 0,
                             discharge_w=150 if discharge else 0,
                             ac_discharge_w=150 if discharge else 0))
        result = full_charge_days(rows, [], [dict(timestamp=t, pv_w=300)], t+7200)[0]
        self.assertEqual(result['discharge_at'], t+4500)
        self.assertEqual(result['discharge_seconds'], 2700)
        self.assertIsNone(result['discharge_end_at'])

    def test_brief_discharge_not_an_event_and_missing_not_duration(self):
        t=1000
        short=[dict(timestamp=t+i,charge_w=0,discharge_w=200 if i<60 else 0,
                    ac_discharge_w=200 if i<60 else 0) for i in range(0,181,15)]
        self.assertIsNone(battery_cycle(short,t,t+180)['discharge_at'])
        rows=[dict(timestamp=t+i,soc_pct=100-i/180,charge_w=0,discharge_w=200,
                   ac_discharge_w=200) for i in range(0,181,15)]
        rows += [dict(timestamp=t+i,soc_pct=96-i/180,charge_w=0,discharge_w=200,
                      ac_discharge_w=200) for i in range(600,781,15)]
        result=battery_cycle(rows,t,t+780)
        self.assertTrue(result['cycle_incomplete'])
        self.assertEqual(result['discharge_seconds'],360)
        self.assertTrue(result['cycle_pending'])

    def test_missing_power_does_not_confirm_event_across_gap(self):
        rows=[dict(timestamp=i,soc_pct=100-i/150,charge_w=0,
                   discharge_w=100 if i!=60 else None, ac_discharge_w=100)
              for i in range(0,151,15)]
        r=battery_cycle(rows,0,150)
        self.assertIsNone(r['discharge_at'])
        self.assertTrue(r['cycle_incomplete'])

    def test_scheduled_power_at_full_is_not_a_confirmed_discharge(self):
        rows=[dict(timestamp=i,soc_pct=99,charge_w=0,discharge_w=250)
              for i in range(0,301,15)]
        r=battery_cycle(rows,0,300)
        self.assertIsNone(r['discharge_at'])
        self.assertIsNone(r['discharge_seconds'])

    def test_real_ac_discharge_is_confirmed_after_ten_minutes_at_99(self):
        rows=[dict(timestamp=i,soc_pct=99,charge_w=0,discharge_w=80,
                   ac_discharge_w=80) for i in range(0,721,15)]
        r=battery_cycle(rows,0,720)
        self.assertEqual(r['discharge_at'],0)
        self.assertEqual(r['discharge_seconds'],720)

    def test_ongoing_discharge_is_shown_as_pending_before_confirmation(self):
        rows=[dict(timestamp=i,soc_pct=100,charge_w=0,discharge_w=80,
                   ac_discharge_w=80) for i in range(0,301,15)]
        r=battery_cycle(rows,0,300)
        self.assertIsNone(r['discharge_at'])
        self.assertEqual(r['discharge_candidate_at'],0)


if __name__ == '__main__':
    unittest.main()
