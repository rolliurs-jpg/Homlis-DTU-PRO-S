"""Comparaison de périodes closes à partir d'index historiques et locaux."""
from datetime import datetime, time, timedelta
import math


def _num(value):
    try:
        value = float(value)
        return value if math.isfinite(value) and value >= 0 else None
    except (TypeError, ValueError):
        return None


def _boundary(rows, date):
    target = datetime.combine(date, time.min).timestamp()
    candidates = [r for r in rows if abs(r.get('stamp', 0) - target) <= 180]
    if not candidates:
        return None
    row = min(candidates, key=lambda x: abs(x['stamp'] - target))
    hp, hc = _num(row.get('hp_kwh')), _num(row.get('hc_kwh'))
    return (hp, hc) if hp is not None and hc is not None else None


def annual_linky_indexes(rows, year_start, end, origin=None):
    """Achats annuels depuis l'index initial et une mesure locale récente."""
    current = [r for r in rows if year_start <= r.get('stamp', 0) <= end]
    if not current:
        return None
    origin = origin if isinstance(origin, dict) else {}
    expected_date = datetime.fromtimestamp(year_start).date().isoformat()
    if origin.get('date') == expected_date:
        base = (_num(origin.get('hp_kwh')), _num(origin.get('hc_kwh')))
    elif current[0]['stamp'] - year_start <= 180:
        base = (_num(current[0].get('hp_kwh')), _num(current[0].get('hc_kwh')))
    else:
        return None
    if None in base:
        return None
    # Ignore a temporary all-zero reading only when later readings resume
    # at or above the preceding cumulative indexes.
    valid = []
    previous_pair = base
    i = 0
    while i < len(current):
        pair = (_num(current[i].get('hp_kwh')), _num(current[i].get('hc_kwh')))
        if pair == (0, 0) and None not in previous_pair and previous_pair != (0, 0):
            j = i
            while j < len(current) and (_num(current[j].get('hp_kwh')), _num(current[j].get('hc_kwh'))) == (0, 0):
                j += 1
            if j < len(current):
                following = (_num(current[j].get('hp_kwh')), _num(current[j].get('hc_kwh')))
                if None not in following and all(following[k] >= previous_pair[k] for k in range(2)):
                    i = j
                    continue
        valid.append(current[i])
        previous_pair = pair
        i += 1
    current = valid
    previous = base
    for row in current:
        pair = (_num(row.get('hp_kwh')), _num(row.get('hc_kwh')))
        if None in pair or any(pair[i] < previous[i] - 0.025 for i in range(2)):
            return None
        previous = tuple(max(pair[i], previous[i]) for i in range(2))
    latest = current[-1]
    if end - latest['stamp'] > 180:
        return None
    return {'hp_kwh': previous[0]-base[0], 'hc_kwh': previous[1]-base[1], 'timestamp': latest['stamp']}


def update_comparison(baseline, historical, local_rows, now, tariffs, reference_tariffs):
    """Ne compare que des journées entières et vérifie chaque extrémité.

    Le coût est une prolongation de la valeur initiale aux tarifs renseignés ;
    il ne constitue pas un nouveau relevé de facture EDF.
    """
    if not isinstance(baseline, dict) or not isinstance(historical, dict):
        return None
    try:
        base_day = datetime.fromisoformat(baseline['through']).date()
        base_year = int(baseline['reference_year'])
        if base_year != base_day.year - 1 or now.year != base_day.year:
            return None
        base_difference = float(baseline['energy_reduction_kwh'])
        if not math.isfinite(base_difference):
            return None
        ref_base_day = base_day.replace(year=base_year) + timedelta(days=1)
    except (KeyError, TypeError, ValueError):
        return None
    current_base_day = base_day + timedelta(days=1)
    current_base = _boundary(local_rows, current_base_day)
    reference = historical.get('indexes', {})
    ref_base_row = reference.get(ref_base_day.isoformat(), {})
    ref_base = (_num(ref_base_row.get('hp_kwh')), _num(ref_base_row.get('hc_kwh')))
    if current_base is None or None in ref_base:
        return None
    # A missing complete day cannot be silently bridged.
    completed = now.date() - timedelta(days=1)
    # Keep the latest available complete day if a recent midnight reading
    # has not arrived yet.
    while completed > base_day:
        try:
            reference_day = completed.replace(year=base_year) + timedelta(days=1)
        except ValueError:
            completed -= timedelta(days=1)
            continue
        if _boundary(local_rows, completed + timedelta(days=1)) is not None and reference_day.isoformat() in reference:
            break
        completed -= timedelta(days=1)
    if completed <= base_day:
        return None
    try:
        ref_end_day = completed.replace(year=base_year) + timedelta(days=1)
    except ValueError:
        return None
    day = ref_base_day
    previous_reference = None
    while day <= ref_end_day:
        value = reference.get(day.isoformat())
        if not isinstance(value, dict):
            return None
        pair = (_num(value.get('hp_kwh')), _num(value.get('hc_kwh')))
        if None in pair or (previous_reference and any(pair[i] < previous_reference[i] for i in range(2))):
            return None
        previous_reference = pair
        day += timedelta(days=1)
    current_end = _boundary(local_rows, completed + timedelta(days=1))
    end_row = reference[ref_end_day.isoformat()]
    ref_end = (_num(end_row.get('hp_kwh')), _num(end_row.get('hc_kwh')))
    if current_end is None or None in ref_end:
        return None
    ref_delta = [ref_end[i]-ref_base[i] for i in range(2)]
    cur_delta = [current_end[i]-current_base[i] for i in range(2)]
    if any(n < 0 for n in ref_delta + cur_delta):
        return None
    # A reset inside the interval must not be hidden by later consumption.
    first_stamp = datetime.combine(current_base_day, time.min).timestamp() - 180
    last_stamp = datetime.combine(completed + timedelta(days=1), time.min).timestamp() + 180
    previous = None
    for row in local_rows:
        if not first_stamp <= row.get('stamp', 0) <= last_stamp:
            continue
        pair = (_num(row.get('hp_kwh')), _num(row.get('hc_kwh')))
        if None in pair or (previous and any(pair[i] < previous[i] for i in range(2))):
            return None
        previous = pair
    result = dict(baseline)
    result['through'] = completed.isoformat()
    result['energy_reduction_kwh'] = base_difference + sum(ref_delta)-sum(cur_delta)
    result['calculation'] = 'closed_days_linky_edf'
    try:
        base_cost = float(baseline['cost_reduction_eur'])
        if not math.isfinite(base_cost):
            base_cost = None
    except (KeyError, TypeError, ValueError):
        base_cost = None
    rates = [_num(reference_tariffs.get('hp_eur_kwh')), _num(reference_tariffs.get('hc_eur_kwh')),
             _num(tariffs.get('hp_eur_kwh')), _num(tariffs.get('hc_eur_kwh'))]
    if base_cost is not None and all(rate is not None and rate > 0 for rate in rates):
        # Abonnements: sans historique daté, une variation ne peut être établie.
        # On conserve l'écart de départ et actualise l'énergie uniquement.
        result['cost_reduction_eur'] = base_cost + sum(ref_delta[i]*rates[i] for i in range(2)) - sum(cur_delta[i]*rates[i+2] for i in range(2))
        result['cost_note'] = 'Coût calculé selon les tarifs renseignés ; abonnement conservé au point de départ.'
    else:
        result['cost_reduction_eur'] = None
        result['cost_note'] = 'Tarifs nécessaires indisponibles.'
    return result
