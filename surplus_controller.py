"""Régulation locale du HMS ; aucun réglage de batterie modifié."""
import math
import threading
import time

STABILITY_DELAY_S = 60
DISCHARGE_RELEASE_S = 90
MAX_LIMIT_STEP_PCT = 5
GRID_IMPORT_TARGET_W = 0
CHARGING_EXPORT_THRESHOLD_W = -100
CHARGING_EXPORT_CONFIRM_S = 60
CHARGING_CONTROL_STEP_INTERVAL_S = 60
CHARGING_IMPORT_RELEASE_W = 50
HIGH_EXPORT_THRESHOLD_W = -300
HIGH_EXPORT_CONFIRM_S = 30
HIGH_EXPORT_MAX_STEP_PCT = 15
CABANON_PRIORITY_INTERVAL_S = 120
CABANON_PRIORITY_START_HOUR = 12

class SurplusController:
    def __init__(self, proxy, sample, enabled=False, rated_w=1000, dtu=None, native_panels=0,
                 dtu_poll_interval_s=300):
        self.proxy, self.sample = proxy, sample
        self.enabled, self.rated_w = enabled, rated_w
        # After a service restart, an already enabled controller must also
        # re-authorize its proxy commands.  Otherwise only the DTU is limited
        # and the two Bluetooth panels keep injecting at 100 %.
        if self.proxy is not None and hasattr(self.proxy, "config"):
            self.proxy.config["commands_enabled"] = bool(enabled)
        self.dtu = dtu
        # Le DTU-Pro-S actualise son propre état environ toutes les cinq
        # minutes. Garder la même cadence évite de le réveiller sans cesse.
        self.dtu_poll_interval_s = max(60, int(dtu_poll_interval_s))
        # Décalage volontaire de 15 s : la collecte générale de l'application
        # n'ouvre ainsi pas le DTU au même instant que le contrôleur.
        self._next_dtu_poll_at = time.time() + 15.0
        # Les panneaux régulés nativement par un DDSU sont inclus dans le
        # bilan global, mais ne reçoivent jamais de commande de ce programme.
        self.native_panels = max(0, int(native_panels))
        self.full_since = self.last_sample = None
        self.discharge_since = None
        self._battery_probe = None
        self._battery_probe_since = None
        self._battery_probe_after = 0.0
        self.full = False
        self._charging_export_since = None
        self._charging_control = False
        self._charging_last_step = None
        self._high_export_since = None
        self._cabanon_priority_after = 0.0
        # Après un redémarrage alors que le pilotage est déjà actif, ne pas
        # envoyer une consigne 100 % avant d'avoir reconstruit une minute
        # de mesures cohérentes.
        self.hold_until = time.time() + STABILITY_DELAY_S if enabled else 0.0
        # Après une perte de liaison, la reprise doit être automatique mais
        # prudente : une minute de mesures complètes avant toute commande.
        self._awaiting_measurements = False
        # Dernier état DTU connu. Il est conservé pour l'affichage lorsque
        # la régulation est arrêtée, sans maintenir de trafic Modbus.
        self._last_dtu_snapshot = {}
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._state = {}

    def snapshot(self):
        with self._lock:
            return dict(self._state)

    def evaluate(self, s, now):
        p, b = s.get('proxy', {}), s.get('battery', {})
        direct_panels = 6 if self.dtu else 2
        result = dict(mode='automatic' if self.enabled else 'paused', commands_enabled=self.enabled,
                      controlled_panels=direct_panels, native_panels=self.native_panels,
                      managed_panels=direct_panels + self.native_panels,
                      battery_full_confirmed=False, hms1000_limit_pct=None, dtu_limit_pct=100 if self.dtu else None)
        try:
            values = [s['grid_w'], s['timestamp'], b['timestamp'], b['soc_pct'],
                      b['ac_charge_w'], b['ac_discharge_w'], p['power_w'], p['timestamp'], p['limit_pct']]
            if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in values):
                raise ValueError()
            if not all(0 <= now-t <= 45 for t in (s['timestamp'], b['timestamp'], p['timestamp'])):
                raise ValueError()
            if p['state'] != 'online' or not 0 <= b['soc_pct'] <= 100 or not 0 <= p['limit_pct'] <= 100:
                raise ValueError()
            if min(b['ac_charge_w'], b['ac_discharge_w'], p['power_w']) < 0 or self.rated_w <= 0:
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            # Une mesure momentanément absente ne doit pas effacer un plein
            # déjà confirmé : au retour des liaisons, le contrôleur peut
            # reprendre avec cette information, tout en gardant les
            # commandes bloquées jusqu'à avoir des mesures cohérentes.
            # En revanche, une confirmation encore en cours ne traverse pas
            # un trou de mesures.
            self.full_since = self.last_sample = self.discharge_since = None
            self._charging_export_since = None
            self._high_export_since = None
            self._battery_probe = None
            self._battery_probe_since = None
            self._battery_probe_after = now + 300
            # En contrôle à distance, une mesure momentanément absente ne doit
            # jamais relancer toute la production : on garde les dernières
            # consignes connues jusqu'au prochain échantillon complet.
            result.update(battery_full_confirmed=self.full,
                          hms1000_limit_pct=None, dtu_limit_pct=None,
                          write_hold=True,
                          reason='Mesures absentes ou anciennes : consignes précédentes conservées, aucune commande envoyée.')
            return result
        # Le BMS Zendure peut rester à 99 % pendant la phase de finition. Si
        # le réseau reçoit déjà du surplus à ce moment-là, attendre 100 % et
        # la fin absolue de charge crée une injection évitable. On commence
        # donc l'autoconsommation dès 99 % avec un export stable, mais on ne
        # limite jamais une batterie qui charge encore sans surplus réseau.
        if self.last_sample is not None and not 0 <= b['timestamp']-self.last_sample <= 45:
            # Un trou ne doit pas confirmer un plein ; une confirmation déjà
            # acquise reste valable si le nouvel échantillon indique au moins
            # 99 %. Les mesures invalides bloquent toujours les commandes.
            self.full_since = None
            self._charging_export_since = None
            self._high_export_since = None
            if b['soc_pct'] < 99:
                self.full = False
            self.discharge_since = None
        self.last_sample = b['timestamp']
        terminal_export = (b['soc_pct'] >= 99 and b['ac_discharge_w'] <= 20
                           and s['grid_w'] <= -80)
        charging_without_export = b['ac_charge_w'] > 50 and s['grid_w'] > -80
        # Après confirmation, un bref pic de décharge ne doit pas faire
        # basculer instantanément les deux groupes de 2 % à 100 %.
        if b['ac_discharge_w'] > 20:
            if self.discharge_since is None:
                self.discharge_since = b['timestamp']
        else:
            self.discharge_since = None
        sustained_discharge = (self.discharge_since is not None and
                               b['timestamp'] - self.discharge_since >= DISCHARGE_RELEASE_S)
        # À 99 %, une décharge prolongée appelle une hausse progressive de
        # production (prise en compte dans l'erreur ci-dessous), pas un saut
        # automatique à 100 % suivi d'une nouvelle confirmation 30 s après.
        if b['soc_pct'] <= 97 or charging_without_export or (sustained_discharge and b['soc_pct'] < 99):
            self.full_since, self.full = None, False
        elif not self.full:
            battery_at_rest = (b['soc_pct'] >= 98 and b['ac_charge_w'] <= 30
                               and b['ac_discharge_w'] <= 20)
            if terminal_export or battery_at_rest:
                if self.full_since is None:
                    self.full_since = b['timestamp']
                if b['timestamp']-self.full_since >= 30:
                    self.full = True
            else:
                self.full_since = None
        result['battery_full_confirmed'] = self.full
        if not self.full:
            self._battery_probe = None
            self._battery_probe_since = None
        if self.dtu and self.enabled:
            d = s.get('dtu', {})
            try:
                if (d['state'] != 'online'
                        or not 0 <= now-d['timestamp'] <= self.dtu_poll_interval_s + 45):
                    raise ValueError()
                if not all(isinstance(d[k], (int,float)) and not isinstance(d[k],bool) and math.isfinite(d[k]) for k in ('power_w','limit_pct')):
                    raise ValueError()
                if d['power_w'] < 0 or not 2 <= d['limit_pct'] <= 100 or len(set(d['port_limits_pct'])) != 1:
                    raise ValueError()
            except (KeyError, TypeError, ValueError):
                # Une lecture Modbus manquée ne dit rien de l'état de charge
                # de la batterie. On bloque toute écriture tant que le DTU
                # est douteux, mais la confirmation batterie continue pour
                # reprendre la régulation dès que le DTU répond à nouveau.
                self._charging_export_since = None
                self._high_export_since = None
                result.update(hms1000_limit_pct=None, dtu_limit_pct=None,
                              write_hold=True,
                              reason='Mesures DTU absentes ou incohérentes : consignes précédentes conservées, aucune commande envoyée.')
                return result
        if not self.full and self.enabled and self.dtu:
            # Ne brider pendant la charge qu'après un surplus continu : la
            # batterie a d'abord le temps de s'adapter à la production.
            if s['grid_w'] <= CHARGING_EXPORT_THRESHOLD_W and b['ac_discharge_w'] <= 20:
                if self._charging_export_since is None:
                    self._charging_export_since = s['timestamp']
                elif s['timestamp'] - self._charging_export_since >= CHARGING_EXPORT_CONFIRM_S:
                    self._charging_control = True
            else:
                self._charging_export_since = None
            if self._charging_control:
                last_ack = getattr(self.dtu, 'last_command', None)
                if last_ack is not None and last_ack != d['limit_pct']:
                    result.update(hms1000_limit_pct=None, dtu_limit_pct=None,
                                  write_hold=True, awaiting_dtu_confirmation=True,
                                  reason='Attente de confirmation des limites DTU avant nouvelle correction.')
                    return result
                if self._charging_last_step is not None and now - self._charging_last_step < CHARGING_CONTROL_STEP_INTERVAL_S:
                    result.update(hms1000_limit_pct=None, dtu_limit_pct=None,
                                  write_hold=True, awaiting_dtu_confirmation=True,
                                  reason='Observation de la batterie après correction du surplus.')
                    return result
                if b['ac_discharge_w'] > 20:
                    step = MAX_LIMIT_STEP_PCT
                elif s['grid_w'] <= CHARGING_EXPORT_THRESHOLD_W:
                    step = -MAX_LIMIT_STEP_PCT
                elif s['grid_w'] >= CHARGING_IMPORT_RELEASE_W:
                    step = MAX_LIMIT_STEP_PCT
                else:
                    step = 0
                if step:
                    self._charging_last_step = now
                    a = max(1, min(100, round(p['limit_pct'] + step)))
                    z = max(2, min(100, round(d['limit_pct'] + step)))
                    result.update(hms1000_limit_pct=a, dtu_limit_pct=z,
                                  reason='Charge batterie : correction progressive du surplus persistant.')
                    if step > 0 and a == 100 and z == 100:
                        self._charging_control = False
                        self._charging_export_since = None
                    return result
                result.update(hms1000_limit_pct=None, dtu_limit_pct=None,
                              reason='Charge batterie : limites conservées, échange réseau stabilisé.')
                return result
        if self.full:
            self._charging_control = False
            self._charging_export_since = None
            self._charging_last_step = None
        if not self.full:
            self._high_export_since = None
            result.update(hms1000_limit_pct=100, reason='Priorité à la maison et à la charge batterie.')
        elif abs(s['grid_w']-GRID_IMPORT_TARGET_W) <= 15:
            result.update(hms1000_limit_pct=round(p['limit_pct']), reason='Batterie pleine : équilibre réseau atteint.')
        else:
            if s['grid_w'] < GRID_IMPORT_TARGET_W - 15:
                desired = max(0, p['power_w']+s['grid_w']-GRID_IMPORT_TARGET_W)
                target = min(p['limit_pct'], desired/self.rated_w*100)
            else:
                target = p['limit_pct']+(s['grid_w']-GRID_IMPORT_TARGET_W)/self.rated_w*100
            result.update(hms1000_limit_pct=max(1, min(100, round(target))),
                          reason='Batterie pleine ou en finition : régulation des deux panneaux du HMS.')
        if self.dtu and self.enabled and self.full:
            # Piloter par petites corrections sur l'échange réseau observé.
            # Ne jamais convertir une puissance DTU vieille de plusieurs
            # minutes directement en un nouveau plafond extrême.
            last_ack = getattr(self.dtu, 'last_command', None)
            if last_ack is not None and last_ack != d['limit_pct']:
                result.update(hms1000_limit_pct=None, dtu_limit_pct=None,
                              write_hold=True, awaiting_dtu_confirmation=True,
                              reason='Attente de confirmation des limites DTU avant nouvelle correction.')
                return result
            error = s['grid_w'] - GRID_IMPORT_TARGET_W + b['ac_discharge_w']
            if s['grid_w'] <= HIGH_EXPORT_THRESHOLD_W and b['ac_discharge_w'] <= 20:
                if self._high_export_since is None:
                    self._high_export_since = s['timestamp']
            else:
                self._high_export_since = None
            confirmed_high_export = (self._high_export_since is not None and
                                     s['timestamp'] - self._high_export_since >= HIGH_EXPORT_CONFIRM_S)
            reduction_cap = HIGH_EXPORT_MAX_STEP_PCT if confirmed_high_export else MAX_LIMIT_STEP_PCT
            step = 0 if abs(error) <= 15 else max(-reduction_cap, min(MAX_LIMIT_STEP_PCT, error / (self.rated_w+self.dtu.rated_w)*100))
            # Une décharge persistante peut être masquée par la bande morte.
            # Essai unique de +1 % par groupe après 60 s de données continues,
            # puis observation et retour arrière si la batterie ne réagit pas.
            probe = self._battery_probe
            if probe is not None:
                elapsed = b['timestamp'] - probe['time']
                proxy_confirmed = p['limit_pct'] == min(100, round(probe['proxy_limit'])+1)
                if elapsed < 60 or (not proxy_confirmed and elapsed < 180):
                    result.update(hms1000_limit_pct=None, dtu_limit_pct=None,
                                  write_hold=True, awaiting_dtu_confirmation=True,
                                  reason='Observation de la réaction de la batterie après ajustement.')
                    return result
                improved = (proxy_confirmed and b['ac_discharge_w'] <= probe['discharge'] - 15
                            and s['grid_w'] >= probe['grid_w'] - 15)
                self._battery_probe = None
                self._battery_probe_since = None
                self._battery_probe_after = now + 300
                if not improved:
                    result.update(hms1000_limit_pct=probe['proxy_limit'],
                                  dtu_limit_pct=probe['dtu_limit'],
                                  reason='Décharge inchangée : retour aux limites avant essai.')
                    return result
            needs_probe = (abs(error) <= 15 and b['ac_discharge_w'] >= 40 and
                           s['grid_w'] <= -10 and d['limit_pct'] < 100 and
                           p['limit_pct'] < 100 and now >= self._battery_probe_after)
            if needs_probe:
                if self._battery_probe_since is None:
                    self._battery_probe_since = b['timestamp']
                if b['timestamp'] - self._battery_probe_since >= 60:
                    self._battery_probe = dict(time=b['timestamp'], discharge=b['ac_discharge_w'], grid_w=s['grid_w'],
                                               proxy_limit=p['limit_pct'], dtu_limit=d['limit_pct'])
                    result.update(hms1000_limit_pct=min(100, round(p['limit_pct'])+1),
                                  dtu_limit_pct=min(100, round(d['limit_pct'])+1),
                                  reason='Essai limité : vérifier la réaction de la batterie.')
                    return result
            else:
                self._battery_probe_since = None
            a = max(1, min(100, round(p['limit_pct'] + step)))
            z = max(2, min(100, round(d['limit_pct'] + step)))
            # Après midi, rééquilibrer lentement des plafonds qui se sont
            # écartés. Le cabanon doit déjà produire près de sa limite : ne
            # pas réduire l'autre groupe pour un cabanon à l'ombre. Les
            # contrôles de fraîcheur et de confirmation précèdent ce bloc.
            if (time.localtime(now).tm_hour >= CABANON_PRIORITY_START_HOUR
                    and now >= self._cabanon_priority_after
                    and abs(s['grid_w']) <= 15 and b['ac_discharge_w'] <= 20
                    and abs(error) <= 15 and self._battery_probe is None
                    and now - d['timestamp'] <= 90
                    and 1 <= p['limit_pct'] <= 96
                    and d['limit_pct'] - p['limit_pct'] >= 8
                    and p['power_w'] >= max(10, p['limit_pct'] * self.rated_w / 200)
                    and self.dtu.rated_w > 0):
                increment = min(4, 100 - round(p['limit_pct']))
                decrement = max(1, round(increment * self.rated_w / self.dtu.rated_w))
                if increment > 0 and round(d['limit_pct']) - decrement >= 2:
                    a = round(p['limit_pct']) + increment
                    z = round(d['limit_pct']) - decrement
                    self._cabanon_priority_after = now + CABANON_PRIORITY_INTERVAL_S
                    result.update(hms1000_limit_pct=a, dtu_limit_pct=z,
                                  reason='Après-midi : priorité progressive aux panneaux du cabanon.')
                    return result
            result.update(hms1000_limit_pct=a, dtu_limit_pct=z,
                          reason='Batterie pleine : correction progressive des six panneaux.')
        dtu_power = d['power_w'] if self.dtu and self.enabled else 0
        result['uncontrolled_surplus_w'] = round(max(0, -s['grid_w']-p['power_w']-dtu_power), 1)
        if result['uncontrolled_surplus_w'] > 30:
            result['reason'] += ' Surplus des autres panneaux non pilotés.'
        return result

    def set_enabled(self, enabled):
        if not isinstance(enabled, bool):
            raise ValueError("Activation attendue : oui ou non")
        with self._lock:
            self.enabled = enabled
            self.full_since = self.last_sample = self.discharge_since = None
            self._charging_export_since = None
            self._charging_control = False
            self._charging_last_step = None
            self._high_export_since = None
            self._battery_probe = self._battery_probe_since = None
            self._battery_probe_after = 0.0
            self.full = False
            # Une prise en main après l'arrêt du zéro-injection Hoymiles ne
            # doit jamais commencer par une hausse de production. On conserve
            # les limites observées pendant une minute de mesures stables.
            self.hold_until = time.time() + STABILITY_DELAY_S if enabled else 0.0
            self._awaiting_measurements = False
            # La désactivation demande explicitement 100 % au HMS ; le proxy
            # doit donc rester autorisé à transmettre cette unique consigne.
            self.proxy.config["commands_enabled"] = True
            if not enabled:
                self.proxy.request_limit(100)
            direct_panels = 6 if self.dtu else 2
            self._state = dict(mode="automatic" if enabled else "paused", commands_enabled=enabled,
                               controlled_panels=direct_panels, native_panels=self.native_panels,
                               managed_panels=direct_panels + self.native_panels,
                               hms1000_limit_pct=100, dtu_limit_pct=100 if self.dtu else None,
                               reason="Validation des mesures pendant 1 min : limites actuelles conservées." if enabled else "Gestion arrêtée : retour à 100 % demandé.")

    def network_gate(self, result, now):
        """Réarme automatiquement la régulation après le retour des liaisons."""
        if not self.enabled:
            self._awaiting_measurements = False
            return False
        if result.get('write_hold'):
            self._awaiting_measurements = True
            return True
        if self._awaiting_measurements:
            self._awaiting_measurements = False
            self.hold_until = now + STABILITY_DELAY_S
            result['reason'] = 'Liaisons rétablies : validation des mesures pendant 1 min avant reprise automatique.'
            return True
        return now < self.hold_until

    def start(self):
        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _worker(self):
        while not self._stop.is_set():
            try:
                sample = self.sample()
                if self.dtu and self.enabled:
                    # Le Shelly, la batterie et le proxy restent lus à leur
                    # propre cadence pour la sécurité. Seul le DTU est
                    # interrogé toutes les cinq minutes, et jamais en même
                    # temps qu'une autre transaction DTU (verrou partagé).
                    now = time.time()
                    if now >= self._next_dtu_poll_at:
                        self._next_dtu_poll_at = now + self.dtu_poll_interval_s
                        self._last_dtu_snapshot = self.dtu.snapshot()
                    sample['dtu'] = dict(self._last_dtu_snapshot)
                elif self.dtu:
                    sample['dtu'] = dict(self._last_dtu_snapshot)
            except Exception:
                sample = {}
            with self._lock:
                result = self.evaluate(sample, time.time())
                now = time.time()
                target = result.get('hms1000_limit_pct')
                # Attendre le retour d'une commande n'est pas une perte de
                # réseau : ne pas redémarrer le délai de stabilité pour chaque
                # ajustement confirmé.
                hold = (True if result.get('awaiting_dtu_confirmation')
                        else self.network_gate(result, now))
                if hold:
                    if not result.get('write_hold') and not result.get('reason', '').startswith('Liaisons rétablies'):
                        result['reason'] = 'Connexion rétablie : délai de stabilité de 1 min avant reprise, aucune commande envoyée.'
                    result['write_hold'] = True
                    result['hold_remaining_s'] = max(0, int(math.ceil(self.hold_until - now)))
                suppress_writes = hold or bool(result.get('write_hold'))
                if self.enabled and not suppress_writes and target is not None:
                    self.proxy.request_limit(target)
                if not self.enabled:
                    if self.proxy.config.get('commands_enabled'):
                        self.proxy.request_limit(100)
                    result.update(hms1000_limit_pct=100, reason='Gestion arrêtée : retour à 100 % demandé si la liaison répond.')
                if self.dtu:
                    result['dtu'] = sample.get('dtu', {})
                    # En mode arrêté, le DTU reste sous le contrôle natif du
                    # DDSU : observer sa limite ne doit jamais lui écrire 100
                    # % en boucle. Les commandes Modbus ne sont autorisées
                    # qu'après une activation explicite de la régulation.
                    if self.enabled and not suppress_writes and result.get('dtu_limit_pct') is not None:
                        try:
                            previous_command = getattr(self.dtu, 'last_command', None)
                            self.dtu.request_limit(result['dtu_limit_pct'], result['dtu'])
                            if getattr(self.dtu, 'last_command', None) != previous_command:
                                # Une seule lecture de confirmation au prochain
                                # cycle ; en cas d'échec, la cadence normale et
                                # le blocage de sécurité restent en vigueur.
                                self._next_dtu_poll_at = min(self._next_dtu_poll_at, now + 30)
                        except Exception as exc:
                            detail = str(exc).strip()
                            result['dtu_command_error'] = type(exc).__name__ + (': ' + detail if detail else '')
                            result['reason'] += ' Commande DTU non confirmée ; retour du HMS à 100 % demandé.'
                            self.proxy.request_limit(100)
                            # Un refus du DTU ne signifie pas que la batterie
                            # a cessé d'être pleine. Conserver cet état permet
                            # de reprendre la régulation dès que la commande
                            # est à nouveau acceptée, sans attendre un nouveau
                            # cycle complet de charge.
                self._state = result
            self._stop.wait(30)
