"""Mesure réseau Zendure locale : lecture seule, fraîcheur contrôlée."""
import json
import math
import time
from urllib.request import urlopen


def validate_grid(payload, now=None, max_age=10, future_tolerance=2):
    now = time.time() if now is None else now
    if not isinstance(payload, dict):
        raise ValueError('réponse compteur invalide')
    power, stamp = payload.get('total_power'), payload.get('timestamp')
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in (power, stamp, now)):
        raise ValueError('puissance ou date invalide')
    if not -future_tolerance <= now - stamp <= max_age:
        raise ValueError('mesure compteur ancienne ou future')
    if abs(power) > 25000:
        raise ValueError('puissance compteur incohérente')
    return {'grid_w': float(power), 'timestamp': float(stamp)}


def read_grid(host, timeout=3):
    if not isinstance(host, str) or not host or any(c in host for c in '/?#@ \t\r\n'):
        raise ValueError('adresse compteur invalide')
    with urlopen(f'http://{host}/properties/report', timeout=timeout) as response:
        if response.status != 200:
            raise ValueError('compteur indisponible')
        payload = json.loads(response.read(65536).decode('utf-8'))
    return validate_grid(payload)
