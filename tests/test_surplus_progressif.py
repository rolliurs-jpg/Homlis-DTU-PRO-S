import importlib.util
import pathlib
import unittest
from unittest.mock import patch

import surplus_controller as module

class FakeDTU:
    rated_w = 2000
    last_command = None

class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.dtu = FakeDTU()
        self.control = module.SurplusController(None, None, enabled=True, dtu=self.dtu)
    def sample(self, t, grid=-300, soc=100, charge=0, discharge=0, limit=100):
        return {'timestamp': t, 'grid_w': grid,
                'battery': {'timestamp':t,'soc_pct':soc,'ac_charge_w':charge,'ac_discharge_w':discharge},
                'proxy': {'state':'online','timestamp':t,'power_w':300,'limit_pct':limit},
                'dtu': {'state':'online','timestamp':t,'power_w':600,'limit_pct':limit,'port_limits_pct':[limit]*4}}
    def full(self):
        for t in (1000,1015,1030): result=self.control.evaluate(self.sample(t), t)
        self.assertTrue(result['battery_full_confirmed'])
        return result
    def test_confirmation_and_bounded_steps(self):
        result=self.full()
        self.assertEqual((result['dtu_limit_pct'],result['hms1000_limit_pct']),(95,95))
        result=self.control.evaluate(self.sample(1045,grid=300,limit=60),1045)
        self.assertEqual((result['dtu_limit_pct'],result['hms1000_limit_pct']),(65,65))
    def test_brief_discharge_does_not_restore_all(self):
        self.full()
        a=self.control.evaluate(self.sample(1045,grid=-100,soc=99,discharge=108,limit=35),1045)
        b=self.control.evaluate(self.sample(1060,grid=-100,soc=99,discharge=0,limit=35),1060)
        self.assertTrue(a['battery_full_confirmed']); self.assertTrue(b['battery_full_confirmed'])
        self.assertLessEqual(a['dtu_limit_pct'],40)
    def test_long_discharge_or_recharge_restores_priority(self):
        self.full()
        for t in (1045,1075,1105,1135):
            r=self.control.evaluate(self.sample(t,grid=0,soc=98,discharge=100,limit=35),t)
        self.assertFalse(r['battery_full_confirmed']); self.assertEqual(r['dtu_limit_pct'],100)
        self.full()
        r=self.control.evaluate(self.sample(1145,grid=0,soc=99,charge=100,limit=35),1145)
        self.assertFalse(r['battery_full_confirmed']);self.assertEqual(r['dtu_limit_pct'],100)
    def test_99_percent_and_sustained_discharge_avoids_oscillating_to_100(self):
        self.full()
        for t in (1045,1075,1105,1135,1165):
            r=self.control.evaluate(self.sample(t,grid=-100,soc=99,discharge=100,limit=35),t)
            self.assertTrue(r['battery_full_confirmed'])
            if r.get('write_hold'):
                self.assertIsNone(r['dtu_limit_pct'])
            else:
                self.assertLess(r['dtu_limit_pct'],100)
    def test_sustained_discharge_at_99_releases_when_level_drops(self):
        self.full()
        for t in (1045,1075,1105,1135):
            self.control.evaluate(self.sample(t,grid=0,soc=99,discharge=100,limit=35),t)
        r=self.control.evaluate(self.sample(1165,grid=0,soc=98,discharge=100,limit=35),1165)
        self.assertFalse(r['battery_full_confirmed'])
        self.assertEqual(r['dtu_limit_pct'],100)
    def test_gap_preserves_confirmed_full_when_99_percent(self):
        self.full()
        r=self.control.evaluate(self.sample(1100,grid=-100,soc=99,limit=35),1100)
        self.assertTrue(r['battery_full_confirmed'])
        self.assertLess(r['dtu_limit_pct'],100)
    def test_gap_cannot_create_full_confirmation(self):
        self.control.evaluate(self.sample(1000,soc=99),1000)
        self.assertFalse(self.control.evaluate(self.sample(1100,soc=99),1100)['battery_full_confirmed'])
    def test_low_battery_immediately_restores_charging(self):
        self.full();r=self.control.evaluate(self.sample(1045,soc=97,limit=20),1045)
        self.assertFalse(r['battery_full_confirmed']);self.assertEqual(r['dtu_limit_pct'],100)
    def test_unconfirmed_command_holds_and_loss_holds(self):
        self.full();self.dtu.last_command=95
        r=self.control.evaluate(self.sample(1045,limit=100),1045)
        self.assertTrue(r['write_hold']);self.assertIsNone(r['dtu_limit_pct'])
        r=self.control.evaluate({},1060);self.assertTrue(r['write_hold'])
        s=self.sample(1075,limit=95);s['dtu']['state']='offline'
        self.assertTrue(self.control.evaluate(s,1075)['write_hold'])
    def test_readback_allows_another_small_step(self):
        self.full();self.dtu.last_command=95
        r=self.control.evaluate(self.sample(1045,limit=95),1045)
        self.assertEqual(r['dtu_limit_pct'],90)
    def test_battery_discharge_causes_increase_when_grid_balanced(self):
        self.full();r=self.control.evaluate(self.sample(1045,grid=30,soc=99,discharge=300,limit=35),1045)
        self.assertEqual(r['dtu_limit_pct'],40)
    def test_worker_schedules_one_confirmation_after_write(self):
        class Proxy:
            config={}
            def request_limit(self, value): self.last=value
        class Dtu(FakeDTU):
            def request_limit(self,value,snapshot): self.last_command=value
        class Stop:
            done=False
            def is_set(self): return self.done
            def wait(self,seconds): self.done=True
        dtu=Dtu(); sample=self.sample(1100,limit=100)
        controller=module.SurplusController(Proxy(),lambda:sample,enabled=True,dtu=dtu)
        controller._last_dtu_snapshot=sample['dtu']; controller._next_dtu_poll_at=1400
        controller.full=True; controller.last_sample=1085; controller.hold_until=0
        controller._stop=Stop()
        with patch.object(module.time,'time',return_value=1100): controller._worker()
        self.assertEqual(dtu.last_command,95)
        self.assertEqual(controller._next_dtu_poll_at,1130)
    def test_pending_confirmation_does_not_trigger_network_recovery_delay(self):
        self.full();self.dtu.last_command=95
        r=self.control.evaluate(self.sample(1045,limit=100),1045)
        self.assertTrue(r['awaiting_dtu_confirmation'])
        self.assertFalse(self.control._awaiting_measurements)
    def probe_start(self):
        self.full()
        for t in (1045,1075,1105):
            r=self.control.evaluate(self.sample(t,grid=-55,soc=99,discharge=65,limit=35),t)
        self.assertEqual((r['dtu_limit_pct'],r['hms1000_limit_pct']),(36,36))
    def test_one_probe_then_revert_when_battery_does_not_react(self):
        self.probe_start()
        r=self.control.evaluate(self.sample(1135,grid=-75,soc=99,discharge=65,limit=36),1135)
        self.assertTrue(r['write_hold'])
        r=self.control.evaluate(self.sample(1165,grid=-85,soc=99,discharge=65,limit=36),1165)
        self.assertEqual((r['dtu_limit_pct'],r['hms1000_limit_pct']),(35,35))
        self.assertIn('retour aux limites',r['reason'])
    def test_probe_kept_when_battery_discharge_falls(self):
        self.probe_start()
        self.control.evaluate(self.sample(1135,grid=-55,soc=99,discharge=45,limit=36),1135)
        r=self.control.evaluate(self.sample(1165,grid=-55,soc=99,discharge=35,limit=36),1165)
        self.assertNotEqual(r.get('reason'),'Décharge inchangée : retour aux limites avant essai.')
        self.assertGreaterEqual(r['dtu_limit_pct'],35)
    def test_probe_is_reverted_if_export_rises_despite_discharge_drop(self):
        self.probe_start()
        self.control.evaluate(self.sample(1135,grid=-85,soc=99,discharge=40,limit=36),1135)
        r=self.control.evaluate(self.sample(1165,grid=-85,soc=99,discharge=35,limit=36),1165)
        self.assertEqual((r['dtu_limit_pct'],r['hms1000_limit_pct']),(35,35))
    def test_probe_waits_for_proxy_confirmation_and_times_out_safely(self):
        self.probe_start()
        for t in (1135,1165,1195,1225,1255):
            s=self.sample(t,grid=-55,soc=99,discharge=65,limit=35)
            s['dtu']['limit_pct']=36;s['dtu']['port_limits_pct']=[36]*4
            r=self.control.evaluate(s,t)
            self.assertTrue(r['write_hold'])
        s=self.sample(1285,grid=-55,soc=99,discharge=65,limit=35)
        s['dtu']['limit_pct']=36;s['dtu']['port_limits_pct']=[36]*4
        r=self.control.evaluate(s,1285)
        self.assertEqual((r['dtu_limit_pct'],r['hms1000_limit_pct']),(35,35))
    def test_probe_stops_on_stale_data(self):
        self.probe_start()
        r=self.control.evaluate({},1135)
        self.assertTrue(r['write_hold'])
        self.assertIsNone(self.control._battery_probe)
    def test_probe_never_overrides_low_battery_priority(self):
        self.probe_start()
        r=self.control.evaluate(self.sample(1135,grid=0,soc=97,charge=100,limit=36),1135)
        self.assertFalse(r['battery_full_confirmed'])
        self.assertEqual(r['dtu_limit_pct'],100)
if __name__ == '__main__': unittest.main()
