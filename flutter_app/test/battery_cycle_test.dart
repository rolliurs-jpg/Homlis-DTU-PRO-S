import 'package:flutter_test/flutter_test.dart';
import 'package:mon_solaire_mobile/battery_cycle.dart';

void main() {
  test('affiche le niveau mesuré au début de la charge', () {
    final cycle = summarizeCycle({'date':'2026-12-08','charge_start_soc_pct':21}, {}, DateTime(2026,12,8));
    expect(cycle.chargeStartSoc, '21 %');
    final missing = summarizeCycle({'date':'2026-12-08','charge_start_soc_pct':null}, {}, DateTime(2026,12,8));
    expect(missing.chargeStartSoc, '—');
  });
  test('affiche la fin de charge du jour sans plein ni recharge du cycle', () {
    final start=DateTime(2026,12,7,8,28).millisecondsSinceEpoch/1000, end=DateTime(2026,12,7,15,10).millisecondsSinceEpoch/1000;
    final cycle=summarizeCycle({'date':'2026-12-07','charge_start_at':start,'daily_charge_end_at':end}, {}, DateTime(2026,12,8));
    expect(cycle.chargeEnd, '15:10');
  });
  test('affiche uniquement l’heure de fin de charge, sans répéter le niveau', () {
    final end=DateTime(2026,12,21,2,30).millisecondsSinceEpoch/1000;
    for (final level in [100, 67]) {
      final cycle=summarizeCycle({'date':'2026-12-21','charge_start_at':end-300,'daily_charge_end_at':end,'daily_charge_end_soc_pct':level}, {}, DateTime(2026,12,21));
      expect(cycle.chargeEnd, '02:30');
    }
  });
  test('affiche la charge confirmée du jour pendant la recharge', () {
    final now=DateTime(2026,12,7,9), start=DateTime(2026,12,7,8,28).millisecondsSinceEpoch/1000;
    final cycle=summarizeCycle({'date':'2026-12-07','ongoing':true,'charge_start_at':start}, {'battery_timestamp':now.millisecondsSinceEpoch/1000,'battery_ac_charge_w':300}, now);
    expect(cycle.chargeStart, '08:28');
    expect(cycle.explanation, isNot(contains('sera ajoutée')));
  });
  test('un bilan sans plein affiche les heures et la fin de décharge', () {
    final now = DateTime(2026,11,27,19,0), start = DateTime(2026,11,27,15,18).millisecondsSinceEpoch / 1000, end = DateTime(2026,11,27,17,24).millisecondsSinceEpoch / 1000;
    final cycle = summarizeCycle({'date':'2026-11-27','ongoing':true,'discharge_at':start,'discharge_end_at':end,'display':['2026-11-27','—','Indisponible','17:13','15:18','2 h 06 min','—','—']}, {'battery_timestamp':now.millisecondsSinceEpoch/1000,'battery_ac_charge_w':0,'battery_ac_discharge_w':0}, now);
    expect(cycle.status,'Bilan en cours · sans plein');
    expect(cycle.solarEnd,'17:13');
    expect(cycle.dischargeStart,'15:18');
    expect(cycle.dischargeEnd,'17:24');
    expect(cycle.durationLabel,'Temps de décharge cumulé');
    expect(cycle.surplus,'Non applicable sans plein');
  });
  test('décharge active et attente de fin ne sont pas confondues', () {
    final now=DateTime(2026,11,27,19), start=DateTime(2026,11,27,18).millisecondsSinceEpoch/1000;
    final cycle=summarizeCycle({'date':'2026-11-27','ongoing':true,'discharge_at':start,'display':['2026-11-27','—','—','En attente','18:00','1 h','—','—']}, {'battery_timestamp':now.millisecondsSinceEpoch/1000,'battery_ac_charge_w':0,'battery_ac_discharge_w':200}, now);
    expect(cycle.dischargeEnd,'En attente');
    expect(cycle.durationLabel,'Temps en décharge en cours');
  });
  test('affiche uniquement les niveaux réellement mesurés', () {
    final now = DateTime(2026, 12, 4, 9);
    final cycle = summarizeCycle({'date':'2026-12-03', 'discharge_start_soc_pct': 76, 'discharge_end_soc_pct': 20}, {}, now);
    expect(cycle.startSoc, '76 %');
    expect(cycle.endSoc, '20 %');
    final missing = summarizeCycle({'date':'2026-12-03', 'discharge_start_soc_pct': null, 'discharge_end_soc_pct': 101}, {}, now);
    expect(missing.startSoc, '—');
    expect(missing.endSoc, '—');
  });
  test('affiche la fin de charge sans exiger un plein', () {
    final now = DateTime(2026, 12, 5, 15);
    final recharge = DateTime(2026, 12, 5, 10, 6).millisecondsSinceEpoch / 1000;
    final end = DateTime(2026, 12, 5, 14, 42).millisecondsSinceEpoch / 1000;
    final cycle = summarizeCycle({'date':'2026-12-05', 'ongoing':true, 'recharge_at':recharge, 'charge_end_at':end, 'display':['2026-12-05','—','—','—','—','—','10:06','—']}, {}, now);
    expect(cycle.recharge, '10:06');
    expect(cycle.chargeEnd, '14:42');
  });
}
