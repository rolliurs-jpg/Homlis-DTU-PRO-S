"""Historique réseau signé du Smart Meter, séparé des relevés Shelly."""
import csv
from datetime import datetime
from pathlib import Path

from smart_grid import read_grid


class SmartGridHistory:
    def __init__(self, base, host):
        self.path = Path(base) / 'smart_meter_grid_log.csv'
        self.host = host
        self.values = {}
        if self.path.exists():
            with self.path.open(encoding='utf-8', newline='') as stream:
                for row in csv.DictReader(stream):
                    key = row.get('date_heure', '')
                    try:
                        datetime.strptime(key, '%Y-%m-%d %H:%M:%S')
                        value = float(row['grid_w']) if row.get('grid_w') else None
                    except (ValueError, KeyError):
                        continue
                    self.values[key] = value
        self.cutover = min(self.values) if self.values else None

    def record(self, when):
        key = when.strftime('%Y-%m-%d %H:%M:%S')
        try:
            value = read_grid(self.host)['grid_w']
        except Exception:
            value = None
        existed = self.path.exists()
        with self.path.open('a', encoding='utf-8', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=['date_heure', 'grid_w'])
            if not existed:
                writer.writeheader()
            writer.writerow({'date_heure': key, 'grid_w': '' if value is None else value})
        self.values[key] = value
        if self.cutover is None or key < self.cutover:
            self.cutover = key

    def at(self, when):
        key = when.strftime('%Y-%m-%d %H:%M:%S')
        if self.cutover is None or key < self.cutover:
            return False, None
        return True, self.values.get(key)
