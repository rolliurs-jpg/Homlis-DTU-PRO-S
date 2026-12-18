import unittest
from datetime import datetime
from annual_edf_comparison import update_comparison, annual_linky_indexes


class AnnualEdfComparisonTest(unittest.TestCase):
    def test_index_annuel_recent_et_blocage_si_recul(self):
        start = datetime(2026, 1, 1).timestamp()
        now = datetime(2026, 12, 15, 12).timestamp()
        origin = {'date': '2026-01-01', 'hp_kwh': 100, 'hc_kwh': 20}
        rows = [{'stamp': now-60, 'hp_kwh': 105, 'hc_kwh': 22}]
        self.assertEqual(annual_linky_indexes(rows, start, now, origin)['hp_kwh'], 5)
        self.assertIsNone(annual_linky_indexes(rows, start, now+300, origin))
        rows.append({'stamp': now, 'hp_kwh': 104, 'hc_kwh': 22})
        self.assertIsNone(annual_linky_indexes(rows, start, now, origin))

    def test_interruption_zero_et_petit_arrondi(self):
        start = datetime(2026, 1, 1).timestamp()
        now = datetime(2026, 12, 18, 18).timestamp()
        origin = {'date': '2026-01-01', 'hp_kwh': 100, 'hc_kwh': 20}
        rows = [dict(stamp=now-120, hp_kwh=105, hc_kwh=22),
                dict(stamp=now-90, hp_kwh=104.99, hc_kwh=22),
                dict(stamp=now-60, hp_kwh=0, hc_kwh=0),
                dict(stamp=now, hp_kwh=106, hc_kwh=23)]
        result = annual_linky_indexes(rows, start, now, origin)
        self.assertAlmostEqual(result['hp_kwh'], 6)
        self.assertAlmostEqual(result['hc_kwh'], 3)
        rows[-1]['hp_kwh'] = 1
        self.assertIsNone(annual_linky_indexes(rows, start, now, origin))

    def setUp(self):
        self.baseline = {'through': '2026-12-13', 'reference_year': 2025,
                         'energy_reduction_kwh': 1610, 'cost_reduction_eur': 349}
        self.historical = {'indexes': {
            '2025-12-14': {'hp_kwh': 100, 'hc_kwh': 20},
            '2025-12-15': {'hp_kwh': 106, 'hc_kwh': 22}}}
        self.rows = [
            {'stamp': datetime(2026, 12, 14, 0, 0, 42).timestamp(), 'hp_kwh': 500, 'hc_kwh': 100},
            {'stamp': datetime(2026, 12, 15, 0, 0, 59).timestamp(), 'hp_kwh': 501, 'hc_kwh': 100.1}]
        self.current = {'hp_eur_kwh': .2, 'hc_eur_kwh': .1}
        self.old = {'hp_eur_kwh': .16, 'hc_eur_kwh': .12}

    def test_journee_complete_sans_compter_la_journee_en_cours(self):
        r = update_comparison(self.baseline, self.historical, self.rows,
                              datetime(2026, 12, 15, 12), self.current, self.old)
        self.assertEqual(r['through'], '2026-12-14')
        self.assertAlmostEqual(r['energy_reduction_kwh'], 1616.9)
        self.assertAlmostEqual(r['cost_reduction_eur'], 349.99)
        self.assertIn('abonnement', r['cost_note'])

    def test_absence_index_minuit_ou_releve_reference_bloque_la_mise_a_jour(self):
        self.assertIsNone(update_comparison(self.baseline, self.historical, self.rows[:1],
                                            datetime(2026, 12, 15, 12), self.current, self.old))
        self.assertIsNone(update_comparison(self.baseline, {'indexes': {}}, self.rows,
                                            datetime(2026, 12, 15, 12), self.current, self.old))

    def test_tarifs_manquants_naffichent_pas_de_cout_faussement_actualise(self):
        r = update_comparison(self.baseline, self.historical, self.rows,
                              datetime(2026, 12, 15, 12), {}, self.old)
        self.assertIsNone(r['cost_reduction_eur'])

    def test_ancienne_annee_non_reutilisee(self):
        self.assertIsNone(update_comparison(self.baseline, self.historical, self.rows,
                                            datetime(2027, 1, 1), self.current, self.old))


if __name__ == '__main__':
    unittest.main()
