import csv
from battery_monitor import BatteryMonitor, household
from hoymiles_proxy import ProxyReader, DEFAULT_PROXY
from surplus_controller import SurplusController
from dtu_control import DtuControl
from tuya_relay import DtuPowerRecovery, TuyaRelay
from ddsu_watchdog import DdsuWatchdog
from dtu_generation_watchdog import DtuGenerationWatchdog
surplus_controller = None
from surplus_simulation import SurplusSimulation
surplus_simulation = SurplusSimulation()
from monitoring import Monitoring, has_measure, open_settings
import json
import os
import re
import base64
import hashlib
import hmac
import secrets
import shutil
import socket
import subprocess
import threading
import calendar
import atexit
import math
import sys
import tkinter as tk
import webbrowser
from tkinter import filedialog, simpledialog, messagebox, ttk
from bisect import bisect_left
from datetime import datetime, timedelta
from pathlib import Path
from time import monotonic, sleep
from urllib.error import URLError
from urllib.parse import quote
from urllib.request import urlopen

import matplotlib
WEB_ONLY = "--web-only" in sys.argv
# Le backend natif macOS de Matplotlib peut planter avec Python 3.14 lors d'un
# clic sur un bouton. TkAgg est stable sur Apple Silicon et permet les boîtes
# de dialogue Tarifs EDF.
if WEB_ONLY:
    # Collecte et serveur web sans fenêtre, sans icône Python dans le Dock.
    matplotlib.use("Agg")
elif sys.platform == "darwin":
    matplotlib.use("TkAgg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
from matplotlib.animation import FuncAnimation
from matplotlib.lines import Line2D
from matplotlib.offsetbox import AnnotationBbox, TextArea, VPacker
from matplotlib.widgets import Button

try:
    # Le DTU-Pro-S expose les mesures détaillées par Modbus-TCP lorsqu'il est
    # raccordé à la box en Ethernet. Cette dépendance est optionnelle afin de
    # conserver le fonctionnement Wi-Fi direct des anciennes installations.
    from hoymiles_modbus.client import HoymilesModbusTCP
except ImportError:
    HoymilesModbusTCP = None

try:
    from mobile_dashboard import MobileDashboard
    from dashboard_data import DashboardData
except ImportError:
    MobileDashboard = None
    DashboardData = None

try:
    from energy_analysis import analyse_period, create_monthly_pdf, simulate_batteries
except ImportError:
    analyse_period = create_monthly_pdf = simulate_batteries = None

# Version stable destinée à la publication communautaire.
VERSION = "7.0.71"
DEFAULT_DTU_HOST = "dtu.local"
# Le DTU répond aux relevés sur son Wi-Fi direct, tandis que son Modbus TCP
# est exposé sur l'Ethernet derrière le nano-routeur. Les deux chemins ne
# doivent donc pas être confondus.
DEFAULT_DTU_MODBUS_HOST = "dtu-modbus.local"
DTU_WIFI_FALLBACK_INTERVAL_S = 300
# Le DTU-Pro-S actualise ses mesures à sa propre cadence. Une interrogation
# Modbus toutes les cinq minutes est suffisante et évite de relancer son
# serveur TCP pendant une synchronisation S-Miles.
DTU_MODBUS_POLL_INTERVAL_S = 300
# Les cartes par panneau passent par le Wi-Fi direct : elles sont décalées de
# la lecture Modbus principale afin que le DTU ne traite jamais les deux voies
# de communication au même instant.
DTU_PANEL_AFTER_MODBUS_DELAY_S = 45
# La télémétrie détaillée (puissance par panneau) suit la cadence native du
# DTU. Elle ne doit jamais être demandée à chaque rafraîchissement du site.
DTU_PANEL_REFRESH_INTERVAL_S = 300
INTERVAL_MS = 30000
MAX_VISIBLE_POINTS = 300
DIRECT_WINDOW_HOURS = 4
MAX_DTU_LIMIT_PCT = 120.0
DEFAULT_DTU_LIMIT_PCT = 110.0
SAV_CONFIRMATION_REQUEST = (
    "DEMANDE AU SAV HOYMILES — Merci de confirmer la réception de ce fichier, "
    "d'indiquer le résultat de votre analyse des mesures DTU / DDSU / Linky, "
    "et de préciser toute correction, action ou réglage appliqué. "
    "Réponse demandée au contact de votre installation."
)
SENSITIVE_DTU_FIELD = re.compile(
    r"(?:pass(?:word|phrase)?|pwd|psk|wifi[_-]?(?:key|password|passphrase)|"
    r"secret|token|api[_-]?key|credential|enc_rand|ble_id)",
    re.IGNORECASE,
)

# Les mesures restent locales à chaque ordinateur. Windows et macOS utilisent
# leurs emplacements standards, sans changer les noms de fichiers historiques.
if sys.platform == "darwin":
    BASE = Path.home() / "Library" / "Application Support" / "BoiteNoireHoymiles"
else:
    BASE = Path.home() / "AppData" / "Local" / "BoiteNoireHoymiles"
BASE.mkdir(parents=True, exist_ok=True)
CSV_FILE = BASE / "hoymiles_log.csv"
LINKY_INDEX_FILE = BASE / "linky_index_log.csv"
SHELLY_INJECTION_FILE = BASE / "shelly_injection_log.csv"
DTU_WIFI_RECOVERY_LOG = BASE / "dtu_wifi_recovery.log"
DTU_POWER_RECOVERY_LOG = BASE / "dtu_power_recovery.log"
CONFIG_FILE = BASE / "config_v5.json"
IMPORT_DIR = BASE / "Historiques_importes"
IMPORT_DIR.mkdir(parents=True, exist_ok=True)
BACKGROUND_IMAGE = Path(__file__).with_name("fond_solaire.png")
APP_ICON = Path(__file__).with_name("icone_panneau_solaire.ico")

LEGACY_EMPTY_LINKY_CONFIG = {
    "enabled": False,
    "mode": "tcp",
    "host": "",
    "port": 0,
    "timeout_s": 2,
}

DEFAULT_CONFIG = {
    "dtu_host": DEFAULT_DTU_HOST,
    "dtu_modbus_host": DEFAULT_DTU_MODBUS_HOST,
    # Adresse source optionnelle pour la lecture locale du DTU en Wi-Fi direct.
    # Vide : elle est détectée automatiquement à partir de la route réseau.
    "dtu_wifi_local_addr": "",
    # Le firmware DTU ne fournit pas une valeur powerLimit stable en lecture.
    # Ces limites sont des réglages d'affichage déclaratifs : elles ne sont
    # jamais envoyées au DTU par l'application.
    "dtu_wifi_limit_pct": DEFAULT_DTU_LIMIT_PCT,
    "dtu_lan_limit_pct": DEFAULT_DTU_LIMIT_PCT,
    "linky": {
        "enabled": False,
        "mode": "dinky_http",
        "host": "",
        "port": 80,
        "timeout_s": 2,
        "path": "Status 8"
    },
    # Le Shelly Pro EM est lu exclusivement par son API RPC locale. Cette
    # application n'envoie aucune commande au relais, ni aucune modification
    # de configuration du Shelly.
    "shelly": {
        "enabled": sys.platform != "darwin",
        "host": "",
        "port": 80,
        "timeout_s": 2,
        "channel_a_label": "Production panneaux Shelly",
        "channel_b_label": "Réseau EDF — mesure Shelly",
        # Les pinces de courant sont directionnelles. Cette option corrige
        # uniquement la pince A si elle a été posée dans le sens inverse.
        "pv_reverse": False,
        # Sur cette installation, la pince B est positive lors de l'injection
        # vers le réseau. Ce réglage rend le calcul du surplus explicite et
        # peut être changé sans retourner physiquement une pince.
        "grid_export_positive": False,
    },
    "battery": {"enabled": False, "host": "", "port": 80, "timeout_s": 2},
    "shelly2": {"enabled": False, "host": "", "port": 80, "timeout_s": 2, "channel": 0, "reverse": False},
    # Pont Wi-Fi Ethernet qui relie le DTU à la Livebox. Il est suivi comme
    # équipement réseau afin de distinguer une panne du pont d'une panne DTU.
    "tp_link": {"enabled": False, "host": "", "port": 80, "timeout_s": 2},
    # Relais DIN Tongou sur l'alimentation du seul adaptateur du DTU. Son
    # port Tuya local 6668 permet de vérifier sa présence, mais aucune
    # coupure n'est envoyée sans une configuration explicite ultérieure.
    "tongou_relay": {"enabled": False, "host": "", "port": 6668, "timeout_s": 2},
    "hoymiles_proxy": dict(DEFAULT_PROXY),
    "production_complete": False,
    # Commandes opt-in : aucune limitation n'est envoyée tant que
    # l'utilisateur n'a pas explicitement activé la régulation.
    "surplus_control": {
        "enabled": False,
        "rated_w": 1000,
        "dtu_enabled": False,
        # Les quatre panneaux du HMS-2000 sont normalement régulés par le
        # DDSU Hoymiles. Les commandes DTU externes doivent donc être un choix
        # distinct et explicite, jamais une conséquence d'un ancien réglage.
        "dtu_command_enabled": False,
        "dtu_rated_w": 2000,
    },
    "tarifs_edf": {
        "hp_eur_kwh": 0.0,
        "hc_eur_kwh": 0.0,
        "abonnement_mensuel_eur": 0.0,
        "abonnement_journalier_eur": 0.63,
        "plages_hc": "",
        "ddsu_import_positif": True
    },
    # Relevés annuels saisis manuellement lorsqu'ils viennent d'EDF ou de
    # l'application Hoymiles. Ils restent vides par défaut : aucune donnée
    # personnelle n'est distribuée avec le logiciel.
    "annual_real_readings": {
        "start": "",
        "as_of": "",
        "hp_kwh": None,
        "hc_kwh": None,
        "production_kwh": None,
        "export_kwh": None,
        "battery_charge_kwh": None,
        "battery_discharge_kwh": None,
        "battery_start": "",
        "battery_end": "",
        "savings_eur": None,
        # Référence de comparaison, par exemple les relevés EDF et Hoymiles
        # d'une année antérieure. Les tarifs de cette référence restent
        # séparés des tarifs courants afin que l'économie soit traçable.
        "reference_2025": {
            "consumption_start": "",
            "end": "",
            "subscription_start": "",
            "hp_kwh": None,
            "hc_kwh": None,
            "hp_eur_kwh": None,
            "hc_eur_kwh": None,
            "subscription_monthly_eur": None,
        },
    },
    # Désactivé par défaut : l'utilisateur peut l'activer après avoir renseigné
    # son interface et son profil Wi-Fi dédiés au DTU.
    "dtu_wifi_recovery": {
        "enabled": False,
        "interface": "",
        "profile": "",
        "after_minutes": 30,
    },
    # Garde-fous préparés pour la future relance électrique du DTU. Cette
    # fonction reste désactivée tant que les identifiants locaux Tuya ne sont
    # pas configurés et qu'un essai manuel n'a pas été validé.
    "dtu_power_recovery": {
        "enabled": False,
        "after_minutes": 10,
        "off_seconds": 30,
        "boot_seconds": 240,
        "cooldown_minutes": 60,
        "max_attempts": 2,
    },
    # Tableau de bord HTTP en lecture seule. L'écoute sur toutes les interfaces
    # permet l'accès depuis le Wi-Fi local et l'adresse privée Tailscale.
    "mobile_dashboard": {
        "enabled": True,
        "host": "0.0.0.0",
        "port": 8765,
    },
    # Relevés saisis depuis l'espace client EDF, indexés par mois AAAA-MM.
    "releves_edf": {}
}


def safe_dtu_limit_pct(value, fallback=DEFAULT_DTU_LIMIT_PCT):
    """Retourne uniquement une limite d'affichage plausible.

    Certains firmwares DTU ont renvoyé une valeur ``powerLimit`` qui était en
    réalité une puissance ou une donnée brute (par exemple 500 ou 676). Cette
    application ne commande jamais le DTU : 110 % est ici une référence locale
    d'affichage. Une valeur hors de 0–120 % est donc systématiquement ignorée.
    """
    try:
        value = float(value)
    except (TypeError, ValueError):
        return float(fallback)
    return value if 0.0 <= value <= MAX_DTU_LIMIT_PCT else float(fallback)

def load_config():
    if not CONFIG_FILE.exists():
        CONFIG_FILE.write_text(json.dumps(DEFAULT_CONFIG, indent=2), encoding="utf-8")
        return DEFAULT_CONFIG.copy()
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("configuration racine invalide")
        cfg = DEFAULT_CONFIG.copy()
        cfg.update(data)
        saved_linky = data.get("linky", {})
        if not isinstance(saved_linky, dict):
            saved_linky = {}
        # Migration sans toucher aux réglages TCP réellement configurés :
        # l'ancien bloc vide est remplacé par le Dinky installé sur ce site.
        if saved_linky == LEGACY_EMPTY_LINKY_CONFIG:
            saved_linky = DEFAULT_CONFIG["linky"]
        cfg["linky"] = {**DEFAULT_CONFIG["linky"], **saved_linky}
        saved_shelly = data.get("shelly", {})
        if not isinstance(saved_shelly, dict):
            saved_shelly = {}
        cfg["shelly"] = {**DEFAULT_CONFIG["shelly"], **saved_shelly}
        saved_tariffs = data.get("tarifs_edf", {})
        if not isinstance(saved_tariffs, dict):
            saved_tariffs = {}
        cfg["tarifs_edf"] = {**DEFAULT_CONFIG["tarifs_edf"], **saved_tariffs}
        saved_recovery = data.get("dtu_wifi_recovery", {})
        if not isinstance(saved_recovery, dict):
            saved_recovery = {}
        cfg["dtu_wifi_recovery"] = {**DEFAULT_CONFIG["dtu_wifi_recovery"], **saved_recovery}
        saved_tongou = data.get("tongou_relay", {})
        if not isinstance(saved_tongou, dict):
            saved_tongou = {}
        cfg["tongou_relay"] = {**DEFAULT_CONFIG["tongou_relay"], **saved_tongou}
        saved_power_recovery = data.get("dtu_power_recovery", {})
        if not isinstance(saved_power_recovery, dict):
            saved_power_recovery = {}
        cfg["dtu_power_recovery"] = {**DEFAULT_CONFIG["dtu_power_recovery"], **saved_power_recovery}
        saved_mobile = data.get("mobile_dashboard", {})
        if not isinstance(saved_mobile, dict):
            saved_mobile = {}
        cfg["mobile_dashboard"] = {**DEFAULT_CONFIG["mobile_dashboard"], **saved_mobile}
        saved_readings = data.get("releves_edf", {})
        cfg["releves_edf"] = saved_readings if isinstance(saved_readings, dict) else {}
        # Ne jamais conserver dans la configuration une ancienne valeur brute
        # du firmware DTU comme si c'était un pourcentage de limite.
        cfg["dtu_wifi_limit_pct"] = safe_dtu_limit_pct(cfg.get("dtu_wifi_limit_pct"))
        cfg["dtu_lan_limit_pct"] = safe_dtu_limit_pct(cfg.get("dtu_lan_limit_pct"))
        return cfg
    except Exception:
        return DEFAULT_CONFIG.copy()

monitor = Monitoring(BASE)
monitor.start()
atexit.register(monitor.stop)

CONFIG = load_config()
tuya_relay = TuyaRelay()
dtu_power_recovery = DtuPowerRecovery(lambda: CONFIG, tuya_relay, DTU_POWER_RECOVERY_LOG)
proxy_cfg = dict(CONFIG.get("hoymiles_proxy", {}))
proxy_cfg["commands_enabled"] = bool(CONFIG.get("surplus_control", {}).get("enabled", False))
proxy_reader = ProxyReader(proxy_cfg)
proxy_reader.start()
atexit.register(proxy_reader.stop)
battery_monitor = BatteryMonitor(BASE, CONFIG)
battery_monitor.start()
atexit.register(battery_monitor.stop)
HOST = str(CONFIG.get("dtu_host", DEFAULT_DTU_HOST)).strip() or DEFAULT_DTU_HOST
DTU_MODBUS_HOST = (str(CONFIG.get("dtu_modbus_host", DEFAULT_DTU_MODBUS_HOST)).strip()
                   or DEFAULT_DTU_MODBUS_HOST)
SHELLY_A_LABEL = str(CONFIG.get("shelly", {}).get("channel_a_label", "Production panneaux Shelly")).strip() or "Production panneaux Shelly"
SHELLY_B_LABEL = str(CONFIG.get("shelly", {}).get("channel_b_label", "Réseau EDF — mesure Shelly")).strip() or "Réseau EDF — mesure Shelly"

mobile_dashboard = None
mobile_cfg = CONFIG.get("mobile_dashboard", {})


def _launch_classic_interface():
    """Passe du service web invisible au véritable logiciel de bureau."""
    try:
        if sys.platform == "win32":
            chooser = BASE / "CHOISIR_INTERFACE.vbs"
            if not chooser.is_file():
                raise FileNotFoundError(chooser)
            subprocess.Popen(["wscript.exe", str(chooser), "/classic"])
        elif sys.platform == "darwin":
            app = Path("/Applications/Boîte noire Hoymiles.app")
            if not app.is_dir():
                raise FileNotFoundError(app)
            subprocess.Popen(["/usr/bin/open", "-a", str(app), "--args", "--classic"])
        else:
            raise OSError("Système non pris en charge")
    except OSError as exc:
        try:
            (BASE / "lancement_interface_classique.log").write_text(str(exc), encoding="utf-8")
        except OSError:
            pass


SETTINGS_PASSWORD_KEY = "settings_password"
SETTINGS_PASSWORD_ITERATIONS = 240000

def _settings_password_record(config=None):
    record = (config or CONFIG).get(SETTINGS_PASSWORD_KEY)
    return record if isinstance(record, dict) else None

def _settings_password_enabled(config=None):
    record = _settings_password_record(config)
    return bool(record and record.get("salt") and record.get("digest"))

def _verify_settings_password(password, config=None):
    if not isinstance(password, str) or not _settings_password_enabled(config):
        return False
    record = _settings_password_record(config)
    try:
        salt = base64.b64decode(record["salt"], validate=True)
        expected = base64.b64decode(record["digest"], validate=True)
        iterations = int(record.get("iterations", SETTINGS_PASSWORD_ITERATIONS))
        if not salt or iterations < 100000:
            return False
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
        return hmac.compare_digest(digest, expected)
    except (ValueError, TypeError, KeyError):
        return False

def _set_settings_password(config, password):
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, SETTINGS_PASSWORD_ITERATIONS)
    config[SETTINGS_PASSWORD_KEY] = {"salt": base64.b64encode(salt).decode("ascii"), "digest": base64.b64encode(digest).decode("ascii"), "iterations": SETTINGS_PASSWORD_ITERATIONS}

def _write_dashboard_config(updated):
    CONFIG_FILE.write_text(json.dumps(updated, indent=2, ensure_ascii=False), encoding="utf-8")
    CONFIG.clear()
    CONFIG.update(updated)

def dashboard_ui_action(action, _values=None):
    if action == "raspberry_reboot":
        try:
            model = Path('/proc/device-tree/model').read_text(errors='ignore')
        except OSError:
            model = ''
        if 'Raspberry Pi' not in model or not _settings_password_enabled():
            return {"error": "Redémarrage indisponible : Raspberry et mot de passe des réglages requis."}
        if not _verify_settings_password((_values or {}).get('password', '')):
            return {"error": "Mot de passe incorrect."}
        try:
            result = subprocess.run(['/usr/bin/systemctl', '--no-block', 'start', 'boite-noire-redemarrage.service'], capture_output=True, text=True, timeout=10, env={**os.environ, 'SYSTEMD_ASK_PASSWORD': '0'})
            if result.returncode:
                return {"error": "Redémarrage refusé : autorisation système absente ou service indisponible."}
        except (OSError, subprocess.TimeoutExpired):
            return {"error": "Impossible de lancer le redémarrage."}
        return {"ok": True}
    if action == "settings_password":
        values = _values or {}
        current, new_password = values.get("current_password", ""), values.get("new_password", "")
        if not isinstance(current, str) or not isinstance(new_password, str):
            return {"error": "Mot de passe invalide"}
        if _settings_password_enabled() and not _verify_settings_password(current):
            return {"error": "Mot de passe actuel incorrect"}
        updated = json.loads(json.dumps(CONFIG))
        if new_password:
            _set_settings_password(updated, new_password)
            status = "Mot de passe créé." if not _settings_password_enabled() else "Mot de passe modifié."
        else:
            updated.pop(SETTINGS_PASSWORD_KEY, None)
            status = "Protection retirée."
        _write_dashboard_config(updated)
        return {"ok": True, "enabled": bool(new_password), "message": status}
    if action == "surplus_control":
        if surplus_controller is None:
            return {"error": "Gestion en démarrage"}
        enabled = (_values or {}).get("enabled")
        if not isinstance(enabled, bool):
            return {"error": "Activation attendue : oui ou non"}
        CONFIG.setdefault("surplus_control", {})["enabled"] = enabled
        config_file = BASE / "config_v5.json"
        config_file.write_text(json.dumps(CONFIG, ensure_ascii=False, indent=2), encoding="utf-8")
        surplus_controller.set_enabled(enabled)
        return {"ok": True, "enabled": enabled}
    if action == "settings":
        values = _values or {}
        devices = values.get("devices")
        if not isinstance(devices, dict):
            return {"error": "Liste des équipements attendue"}
        allowed = ("linky", "shelly", "battery", "shelly2", "tp_link", "tongou_relay", "hoymiles_proxy", "esp_router")
        updated = json.loads(json.dumps(CONFIG))
        ip_changed = False
        for name in allowed:
            item = devices.get(name)
            if item is None:
                continue
            if not isinstance(item, dict) or not isinstance(item.get("enabled"), bool):
                return {"error": f"Réglage invalide pour {name}"}
            host = str(item.get("host", "")).strip()
            if item["enabled"] and not host:
                return {"error": f"Adresse nécessaire pour {name}"}
            if len(host) > 253 or any(ch.isspace() for ch in host):
                return {"error": f"Adresse invalide pour {name}"}
            previous = CONFIG.get(name, {})
            if previous.get("enabled") != item["enabled"] or str(previous.get("host", "")) != host:
                ip_changed = True
            updated.setdefault(name, {}).update(enabled=item["enabled"], host=host)
        complete = values.get("production_complete")
        reverse = values.get("shelly2_reverse")
        shelly_pv_reverse = values.get("shelly_pv_reverse")
        shelly_grid_reverse = values.get("shelly_grid_reverse")
        if not all(isinstance(value, bool) for value in (complete, reverse, shelly_pv_reverse, shelly_grid_reverse)):
            return {"error": "Choix de production invalide"}
        clamp_changed = (bool(CONFIG.get("shelly", {}).get("pv_reverse")) != shelly_pv_reverse or bool(CONFIG.get("shelly", {}).get("grid_export_positive")) != shelly_grid_reverse or bool(CONFIG.get("shelly2", {}).get("reverse")) != reverse)
        if (ip_changed or clamp_changed) and _settings_password_enabled() and not _verify_settings_password(values.get("settings_password", "")):
            return {"error": "Mot de passe requis pour modifier les adresses IP ou les pinces"}
        updated["production_complete"] = complete
        updated.setdefault("shelly2", {})["reverse"] = reverse
        updated.setdefault("shelly", {})["pv_reverse"] = shelly_pv_reverse
        # La logique historique porte le nom export_positive : basculer le
        # signe de la pince réseau revient exactement à basculer ce réglage.
        updated.setdefault("shelly", {})["grid_export_positive"] = shelly_grid_reverse
        _write_dashboard_config(updated)
        pending_equipment.clear()
        pending_equipment.update({name: {"enabled": updated[name].get("enabled", False),
                                         "host": updated[name].get("host", "")}
                                  for name in allowed})
        return {"ok": True, "restart_required": True}
    if action != "classic":
        return {"error": "Cette action nécessite le logiciel de bureau."}
    # Laisser le temps au serveur de répondre avant que le lanceur arrête le
    # service invisible et libère le port 8765.
    timer = threading.Timer(0.8, _launch_classic_interface)
    timer.daemon = True
    timer.start()
    return {"ok": True}


def dashboard_battery_snapshot():
    row, error = battery_monitor.snapshot()
    row = row or {}
    fields = {"battery_soc_pct": "soc_pct", "battery_timestamp": "timestamp",
              "battery_ac_charge_w": "ac_charge_w", "battery_ac_discharge_w": "ac_discharge_w",
              "battery_charge_w": "charge_w", "battery_discharge_w": "discharge_w"}
    return {key: row.get(value) for key, value in fields.items()}


if MobileDashboard is not None and mobile_cfg.get("enabled", True):
    mobile_dashboard = MobileDashboard(
        host=mobile_cfg.get("host", "0.0.0.0"),
        port=mobile_cfg.get("port", 8765),
        max_history=100000,
    )
    mobile_dashboard.monitoring = monitor.snapshot
    mobile_dashboard.proxy_snapshot = proxy_reader.snapshot
    mobile_dashboard.control_snapshot = lambda: surplus_controller.snapshot() if surplus_controller is not None else {}
    mobile_dashboard.battery_snapshot = dashboard_battery_snapshot
    smart_meter_host = str(CONFIG.get("smart_meter_grid", {}).get("host", "")).strip()
    if smart_meter_host:
        from smart_grid import read_grid
        mobile_dashboard.grid_snapshot = lambda: read_grid(smart_meter_host)
    mobile_dashboard.battery_report = battery_monitor.full_charge_report
    mobile_dashboard.ui_action = dashboard_ui_action
    if DashboardData is not None:
        mobile_dashboard.data_service = DashboardData(BASE, CONFIG, battery_monitor)
    dashboard_started = mobile_dashboard.start()
    atexit.register(mobile_dashboard.stop)
    if not dashboard_started:
        # Un autre collecteur utilise déjà le port : ne jamais enregistrer les
        # mêmes mesures une seconde fois en arrière-plan.
        raise SystemExit(0)

# Une couleur par groupe de sources ; la forme du trait identifie la mesure.
PRIMARY_COLOR = "#00008b"
DINKY_COLOR = "#16a34a"
SHELLY_COLOR = "#ffd000"
SHELLY_GRID_COLOR = SHELLY_COLOR
DDSU_COLOR = "#dc2626"
LIMIT_COLOR = "#2563eb"
PV_COLOR = PRIMARY_COLOR

def equipment_enabled(name):
    """Un équipement configuré reste visible même pendant une panne."""
    return bool(CONFIG.get(name, {}).get("enabled", False))


pending_equipment = {}


def save_config():
    data = json.loads(json.dumps(CONFIG))
    for name, changes in pending_equipment.items():
        data.setdefault(name, {}).update(changes)
    CONFIG_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

times, ac_power, grid_power, power_limit = [], [], [], []
linky_power, shelly_a_power, shelly_b_power = [], [], []
linky_hc_index, linky_hp_index = [], []
follow_now = True
last_success = None
dtu_failures = 0
dtu_failure_since = None
last_dtu_wifi_recovery = None
last_dtu_wifi_fallback_attempt = 0.0
# Cache de la dernière réponse réellement reçue du DTU. Le tableau peut
# continuer d'afficher cette valeur entre deux interrogations sans créer de
# trafic réseau supplémentaire vers le DTU.
last_dtu_payload = None
last_dtu_poll_attempt = 0.0
last_dtu_poll_error = ""
last_dtu_modbus_success_at = 0.0
# Les quatre entrées PV sont publiées par le DTU sur sa liaison Wi-Fi locale.
# Elles servent uniquement à l'affichage des cartes de panneaux : aucune
# consigne n'est déduite de ces valeurs.
last_dtu_wifi_panels = {"state": "waiting", "panels": []}
last_dtu_wifi_panel_attempt = 0.0
dtu_maintenance_paused = False
last_injection_sample_time = None
last_injection_power_w = 0.0
injection_cumulative_wh = 0.0
injection_above_since = None
injection_alert_latched = False
injection_clear_since = None
injection_alert_message = ""
injection_alert_window = None
injection_alert_text = None

INJECTION_ALERT_THRESHOLD_W = 100.0
INJECTION_ALERT_DELAY_S = 180
INJECTION_CLEAR_DELAY_S = 120
INJECTION_FIELDS = [
    "date_heure", "reseau_shelly_w", "injection_w", "intervalle_s",
    "energie_injectee_wh", "cumul_injecte_kwh", "alerte_active",
]


def load_injection_cumulative_wh():
    """Récupère le dernier cumul sans recalculer ni modifier l'historique."""
    if not SHELLY_INJECTION_FILE.exists():
        return 0.0
    try:
        with SHELLY_INJECTION_FILE.open("r", newline="", encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle))
        if not rows:
            return 0.0
        return max(0.0, float(rows[-1].get("cumul_injecte_kwh", 0) or 0) * 1000.0)
    except (OSError, ValueError, TypeError):
        return 0.0


injection_cumulative_wh = load_injection_cumulative_wh()


def signed_shelly_injection_w(grid_power_w):
    """Retourne uniquement l'export réel, indépendamment du sens de la pince."""
    export_positive = bool(CONFIG.get("shelly", {}).get("grid_export_positive", False))
    signed_export = float(grid_power_w) if export_positive else -float(grid_power_w)
    return max(0.0, signed_export)


def finite_mobile_value(value):
    """Convertit une mesure affichable en nombre, sinon en valeur absente."""
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def mobile_point(index):
    """Construit une mesure mobile sans interroger une seconde fois les appareils."""
    dtu_pv = finite_mobile_value(ac_power[index])
    shelly_pv = finite_mobile_value(shelly_a_power[index]) if equipment_enabled("shelly") else None
    shelly_grid = finite_mobile_value(shelly_b_power[index]) if equipment_enabled("shelly") else None
    production = dtu_pv if dtu_pv is not None else shelly_pv
    import_signed = None
    if shelly_grid is not None:
        export_positive = bool(CONFIG.get("shelly", {}).get("grid_export_positive", False))
        import_signed = -shelly_grid if export_positive else shelly_grid
    smart_active, smart_value = smart_grid_history.at(times[index]) if smart_grid_history else (False, None)
    if smart_active:
        import_signed = smart_value
    consumption = None
    if shelly_pv is not None and import_signed is not None:
        consumption = max(0.0, shelly_pv + import_signed)
    battery_row = battery_monitor.at(times[index].timestamp()) if equipment_enabled("battery") or equipment_enabled("shelly2") else {}
    second = None
    partial_house = None
    if equipment_enabled("battery") or equipment_enabled("shelly2"):
        second = battery_row.get("pv2_w") if equipment_enabled("shelly2") else None
        total_known = bool(CONFIG.get("production_complete", False))
        if total_known and not equipment_enabled("shelly2"):
            second = 0.0
        production = shelly_pv + second if shelly_pv is not None and second is not None else None
        battery = battery_row if battery_row.get("ac_charge_w") is not None and battery_row.get("ac_discharge_w") is not None else None
        if not equipment_enabled("battery"):
            battery = {"ac_charge_w": 0.0, "ac_discharge_w": 0.0}
        consumption = household(shelly_pv, second, import_signed, battery, total_known)
        if consumption is None and total_known and second is None and shelly_pv is not None and battery is not None:
            partial_house = household(shelly_pv, 0.0, import_signed, battery, True)
    display_production = production
    partial_production = False
    if production is None:
        display_production = next((value for value in (shelly_pv, dtu_pv, finite_mobile_value(second)) if value is not None), None)
        partial_production = display_production is not None
    return {
        "battery_enabled": equipment_enabled("battery"),
        "battery_soc_pct": battery_row.get("soc_pct"),
        "battery_timestamp": battery_row.get("timestamp"),
        "battery_ac_charge_w": battery_row.get("ac_charge_w"),
        "battery_ac_discharge_w": battery_row.get("ac_discharge_w"),
        "production_complete": bool(CONFIG.get("production_complete", False)),
        "battery_charge_w": battery_row.get("charge_w"),
        "battery_discharge_w": battery_row.get("discharge_w"),
        "pv2_w": battery_row.get("pv2_w"),
        "timestamp": times[index].isoformat(timespec="seconds"),
        "production_w": production,
        "display_production_w": display_production,
        "production_partial": partial_production,
        "consumption_w": consumption,
        "display_consumption_w": consumption if consumption is not None else partial_house,
        "consumption_partial": consumption is None and partial_house is not None,
        "import_w": None if import_signed is None else max(0.0, import_signed),
        "export_w": None if import_signed is None else max(0.0, -import_signed),
        "grid_source": "Smart Meter Zendure" if smart_active else "Shelly Pro EM",
        "linky_w": finite_mobile_value(linky_power[index]) if equipment_enabled("linky") else None,
    }


def mobile_history_today(sample_times, point_at, now):
    """Mesures du jour, avec une interruption visible si les relevés manquent."""
    start = bisect_left(sample_times, now.replace(hour=0, minute=0, second=0, microsecond=0))
    history = []
    for index in range(start, len(sample_times)):
        if index > start and (sample_times[index] - sample_times[index - 1]).total_seconds() > 180:
            history.append({"timestamp": (sample_times[index - 1] + timedelta(seconds=1)).isoformat(timespec="seconds")})
        history.append(point_at(index))
    return history


def publish_mobile_snapshot(dtu_state="waiting"):
    """Publie le dernier état au serveur web local en lecture seule."""
    if mobile_dashboard is None or not times:
        return
    try:
        current = mobile_point(len(times) - 1)
        proxy_snapshot = proxy_reader.snapshot()
        dtu_generation = dtu_generation_watchdog.observe(
            last_dtu_wifi_panels,
            cabanon_power_w=proxy_snapshot.get("power_w"),
        )
        dtu_value = finite_mobile_value(ac_power[-1])
        shelly_pv_value = finite_mobile_value(shelly_a_power[-1])
        shelly_grid_value = finite_mobile_value(shelly_b_power[-1])
        if dtu_value is not None and shelly_pv_value is not None and shelly_grid_value is not None:
            quality = "complete"
        elif dtu_value is None and shelly_pv_value is not None and shelly_grid_value is not None:
            quality = "backup"
        elif any(value is not None for value in (dtu_value, shelly_pv_value, shelly_grid_value)):
            quality = "partial"
        else:
            quality = "missing"
        current.update({
            "production_source": "DTU réelle" if dtu_value is not None else "Secours Shelly" if shelly_pv_value is not None else "Absente",
            "grid_source": "Shelly Pro EM" if shelly_grid_value is not None else "Absente",
            "quality": quality,
            "equipment": {name: equipment_enabled(name) for name in ("linky", "shelly")},
            "dtu_state": dtu_state,
            "linky_state": "online" if finite_mobile_value(linky_power[-1]) is not None else "offline",
            "shelly_state": "online" if finite_mobile_value(shelly_a_power[-1]) is not None else "offline",
            "tp_link_state": network_device_state(CONFIG.get("tp_link", {})),
            "tongou_state": network_device_state(CONFIG.get("tongou_relay", {})),
            "dtu_power_recovery": dtu_power_recovery.snapshot(),
            "ddsu": ddsu_watchdog.snapshot(),
            "dtu_generation": dtu_generation,
        })
        if equipment_enabled("battery") or equipment_enabled("shelly2"):
            current["production_source"] = "Total Shelly" if current["production_w"] is not None else "Production totale incomplète"
            if current.get("production_partial"):
                current["production_source"] = "Production partielle · une source indisponible"
            if current["consumption_w"] is None:
                current["quality"] = "partial"
        history = mobile_history_today(times, mobile_point, datetime.now())
        current["hoymiles_proxy"] = proxy_snapshot
        simulation = surplus_controller.snapshot() if surplus_controller is not None else surplus_simulation.evaluate(current, datetime.now().timestamp())
        # Quand le DDSU Hoymiles pilote nativement les quatre panneaux maison,
        # il n'y a volontairement pas de contrôleur Modbus externe. Conserver
        # les entrées PV lues par Wi-Fi dans l'état web évite de les afficher
        # vides, sans modifier cette régulation native.
        panel_state = dict(last_dtu_wifi_panels)
        if panel_state.get("state") == "online" and panel_state.get("panels"):
            dtu = dict(simulation.get("dtu") or {})
            if not dtu.get("panels"):
                dtu.update(panel_state)
                simulation["dtu"] = dtu
        current["surplus_simulation"] = simulation
        mobile_dashboard.update(current, history)
    except Exception:
        # Le tableau mobile ne doit jamais interrompre la collecte principale.
        pass


def network_device_state(config):
    """Retourne l'état d'un équipement réseau sans interroger son interface.

    Le nano-routeur TP-Link est un pont : une simple ouverture TCP suffit à
    distinguer sa disponibilité de celle du DTU qui est derrière lui.
    """
    if not config.get("enabled"):
        return "disabled"
    host = str(config.get("host") or "").strip()
    try:
        port = int(config.get("port", 80) or 80)
        timeout = float(config.get("timeout_s", 2) or 2)
        if not host:
            return "offline"
        # Certains équipements, notamment le relais Tongou, ne laissent pas
        # toujours leur port de commande local ouvert. Leur interface HTTP
        # reste toutefois disponible : ce second test évite de les afficher
        # à tort en rouge alors qu'ils sont bien joignables.
        for candidate in dict.fromkeys((port, 80)):
            try:
                with socket.create_connection((host, candidate), timeout=timeout):
                    return "online"
            except OSError:
                continue
        return "offline"
    except (OSError, ValueError):
        return "offline"


def show_nonblocking_injection_alert(injection_w, measured_at=None):
    """Affiche l'alerte sans arrêter le minuteur de collecte Matplotlib."""
    global injection_alert_window, injection_alert_text
    parent = dialog_parent()
    if parent is None:
        return
    measured_at = measured_at or datetime.now()
    message = (
        f"Injection détectée le {measured_at:%d/%m/%Y à %H:%M:%S}.\n"
        f"Puissance mesurée au déclenchement : {injection_w:.0f} W.\n\n"
        f"Cumul total enregistré au déclenchement : {injection_cumulative_wh / 1000.0:.3f} kWh.\n"
        "Ce cumul couvre l'historique enregistré, pas seulement cette alerte.\n\n"
        "Cette notification décrit un événement passé.\n"
        "Pour la situation actuelle, consultez le suivi en direct.\n"
        "Les mesures continuent d'être enregistrées en arrière-plan."
    )
    try:
        if injection_alert_window is not None and injection_alert_window.winfo_exists():
            injection_alert_text.set(message)
            injection_alert_window.lift()
            return
    except tk.TclError:
        injection_alert_window = None

    window = tk.Toplevel(parent)
    injection_alert_window = window
    injection_alert_text = tk.StringVar(value=message)
    window.title("Injection réseau détectée")
    window.transient(parent)
    window.resizable(False, False)
    frame = ttk.Frame(window, padding=18)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="⚠ Injection réseau détectée", font=("TkDefaultFont", 12, "bold")).pack(anchor="w")
    ttk.Label(frame, textvariable=injection_alert_text, justify="left", wraplength=430).pack(
        anchor="w", pady=(12, 16)
    )

    def close_alert():
        global injection_alert_window, injection_alert_text
        try:
            window.destroy()
        finally:
            injection_alert_window = None
            injection_alert_text = None

    ttk.Button(frame, text="Fermer", command=close_alert).pack(anchor="e")
    window.protocol("WM_DELETE_WINDOW", close_alert)
    window.after_idle(window.lift)


def record_shelly_injection(measured_at, grid_power_w):
    """Cumule l'injection Shelly et déclenche une seule alerte par épisode."""
    global last_injection_sample_time, last_injection_power_w
    global injection_cumulative_wh, injection_above_since
    global injection_alert_latched, injection_clear_since, injection_alert_message

    injection_w = signed_shelly_injection_w(grid_power_w)
    interval_s = 0.0
    energy_wh = 0.0
    if last_injection_sample_time is not None:
        interval_s = min(max((measured_at - last_injection_sample_time).total_seconds(), 0.0), 180.0)
        energy_wh = ((last_injection_power_w + injection_w) / 2.0) * interval_s / 3600.0
        injection_cumulative_wh += max(0.0, energy_wh)

    if injection_w >= INJECTION_ALERT_THRESHOLD_W:
        injection_clear_since = None
        if injection_above_since is None:
            injection_above_since = measured_at
        sustained_s = (measured_at - injection_above_since).total_seconds()
        injection_alert_message = f"ALERTE : injection Shelly {injection_w:.0f} W"
        if sustained_s >= INJECTION_ALERT_DELAY_S and not injection_alert_latched:
            injection_alert_latched = True
            parent = dialog_parent()
            if parent is not None:
                try:
                    parent.bell()
                except Exception:
                    pass
            show_nonblocking_injection_alert(injection_w, measured_at)
    else:
        injection_above_since = None
        injection_alert_message = ""
        if injection_alert_latched:
            if injection_clear_since is None:
                injection_clear_since = measured_at
            elif (measured_at - injection_clear_since).total_seconds() >= INJECTION_CLEAR_DELAY_S:
                injection_alert_latched = False
                injection_clear_since = None

    new_file = not SHELLY_INJECTION_FILE.exists() or SHELLY_INJECTION_FILE.stat().st_size == 0
    with SHELLY_INJECTION_FILE.open("a", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=INJECTION_FIELDS)
        if new_file:
            writer.writeheader()
        writer.writerow({
            "date_heure": measured_at.strftime("%Y-%m-%d %H:%M:%S"),
            "reseau_shelly_w": round(float(grid_power_w), 1),
            "injection_w": round(injection_w, 1),
            "intervalle_s": round(interval_s, 1),
            "energie_injectee_wh": round(max(0.0, energy_wh), 4),
            "cumul_injecte_kwh": round(injection_cumulative_wh / 1000.0, 6),
            "alerte_active": "oui" if injection_alert_latched else "non",
        })
    last_injection_sample_time = measured_at
    last_injection_power_w = injection_w
    return injection_w

def history_files():
    """V6.2 : un seul historique interne. Aucun fichier du Bureau n'est lu."""
    return [CSV_FILE] if CSV_FILE.exists() else []

CSV_FIELDS = [
    "date_heure", "production_ac_w", "reseau_ddsu_w", "consigne_w", "linky_w",
    "shelly_a_w", "shelly_b_w",
]


def optional_float(row, key):
    value = row.get(key, "")
    return float(value) if value not in ("", None) else float("nan")


def ensure_csv_schema():
    """Ajoute les colonnes Shelly sans perdre l'historique déjà présent."""
    if not CSV_FILE.exists():
        with CSV_FILE.open("w", newline="", encoding="utf-8") as f:
            csv.DictWriter(f, fieldnames=CSV_FIELDS).writeheader()
        return
    try:
        with CSV_FILE.open("r", newline="", encoding="utf-8-sig") as source:
            reader = csv.DictReader(source)
            if reader.fieldnames and all(field in reader.fieldnames for field in CSV_FIELDS):
                return
            rows = list(reader)
        temporary = CSV_FILE.with_suffix(".migration.tmp")
        with temporary.open("w", newline="", encoding="utf-8") as target:
            writer = csv.DictWriter(target, fieldnames=CSV_FIELDS)
            writer.writeheader()
            for row in rows:
                writer.writerow({field: row.get(field, "") for field in CSV_FIELDS})
        temporary.replace(CSV_FILE)
    except OSError:
        # Le programme poursuit avec l'historique existant : la prochaine
        # exécution réessaiera la migration si un antivirus le verrouille.
        pass


ensure_csv_schema()

from smart_grid_history import SmartGridHistory
_smart_host = str(CONFIG.get("smart_meter_grid", {}).get("host", "")).strip()
smart_grid_history = SmartGridHistory(BASE, _smart_host) if _smart_host else None

def record_smart_grid(when):
    if smart_grid_history is not None:
        try:
            smart_grid_history.record(when)
        except OSError as exc:
            print("Historique Smart Meter indisponible :", exc, flush=True)


def parse_history_row(row):
    t = datetime.strptime(row["date_heure"], "%Y-%m-%d %H:%M:%S")
    ac = optional_float(row, "production_ac_w")
    grid = optional_float(row, "reseau_ddsu_w")
    # Compatibilité avec tous les formats d'historique rencontrés.
    if row.get("consigne_w") not in ("", None):
        limit_w = float(row["consigne_w"])
    elif row.get("consigne_dtu_w") not in ("", None):
        limit_w = float(row["consigne_dtu_w"])
    elif row.get("consigne_brute") not in ("", None):
        limit_w = float(row["consigne_brute"]) / 10
    else:
        limit_w = 0.0
    lky_value = optional_float(row, "linky_w")
    return t, ac, grid, limit_w, lky_value, optional_float(row, "shelly_a_w"), optional_float(row, "shelly_b_w")

def load_history():
    """Fusionne tous les CSV, supprime les doublons et trie par date."""
    merged = {}
    loaded_files = []
    for path in history_files():
        try:
            count = 0
            with path.open("r", newline="", encoding="utf-8-sig") as f:
                for row in csv.DictReader(f):
                    try:
                        t, ac, grid, limit_w, lky, shelly_a, shelly_b = parse_history_row(row)
                        # Une seule mesure par seconde. Le fichier principal V5 est prioritaire.
                        if t not in merged or path == CSV_FILE:
                            merged[t] = (ac, grid, limit_w, lky, shelly_a, shelly_b)
                        count += 1
                    except Exception:
                        pass
            if count:
                loaded_files.append((path, count))
        except Exception:
            pass

    # Les anciennes versions pouvaient enregistrer une limite firmware
    # aberrante (par exemple 500 %). On conserve le CSV brut comme preuve,
    # mais l'affichage retrouve la dernière limite réaliste.
    previous_limit = DEFAULT_DTU_LIMIT_PCT
    for t in sorted(merged):
        ac, grid, limit_w, lky, shelly_a, shelly_b = merged[t]
        limit_w = safe_dtu_limit_pct(limit_w, previous_limit)
        previous_limit = limit_w
        times.append(t)
        ac_power.append(ac)
        grid_power.append(grid)
        power_limit.append(limit_w)
        linky_power.append(lky)
        shelly_a_power.append(shelly_a)
        shelly_b_power.append(shelly_b)

    return loaded_files

LOADED_HISTORY_FILES = load_history()

def load_linky_indexes():
    """Charge les index cumulés enregistrés localement par le Dinky."""
    if not LINKY_INDEX_FILE.exists():
        return 0
    count = 0
    try:
        with LINKY_INDEX_FILE.open("r", newline="", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                try:
                    when = datetime.strptime(row["date_heure"], "%Y-%m-%d %H:%M:%S")
                    hc = float(row["hc_kwh"])
                    hp = float(row["hp_kwh"])
                    linky_hc_index.append((when, hc))
                    linky_hp_index.append((when, hp))
                    count += 1
                except (KeyError, TypeError, ValueError):
                    pass
    except OSError:
        pass
    return count

LOADED_LINKY_INDEXES = load_linky_indexes()

if not LINKY_INDEX_FILE.exists():
    with LINKY_INDEX_FILE.open("w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerow(["date_heure", "hc_kwh", "hp_kwh"])

fig, ax = plt.subplots(figsize=(13.5, 7.5))
fig.patch.set_facecolor("#f4f7fb")

def dialog_parent():
    """Retourne la fenêtre Tk sous Windows, ou None pour les boîtes macOS."""
    try:
        window = getattr(plt.get_current_fig_manager(), "window", None)
        return window if hasattr(window, "tk") else None
    except Exception:
        return None

try:
    # Même symbole dans la barre de titre, la barre des tâches et le raccourci Windows.
    manager = plt.get_current_fig_manager()
    if APP_ICON.exists():
        try:
            manager.window.iconbitmap(default=str(APP_ICON))
        except Exception:
            # macOS utilise l'icône de l'application / du lanceur, pas un .ico.
            pass
    # Barre Matplotlib destinée au développement (zoom, pan, sauvegarde) :
    # le logiciel possède ses propres commandes, elle ne doit pas encombrer l'interface.
    toolbar = getattr(manager, "toolbar", None)
    if toolbar is not None:
        toolbar.pack_forget()
        manager._hoymiles_toolbar_hidden = True
except Exception:
    pass
try:
    background_ax = fig.add_axes([0, 0, 1, 1], zorder=-10)
    background_ax.imshow(plt.imread(BACKGROUND_IMAGE), aspect="auto", alpha=0.25)
    background_ax.set_axis_off()
except Exception:
    pass
plt.subplots_adjust(left=0.08, bottom=0.34, right=0.91, top=0.75)

line_ac, = ax.plot([], [], linewidth=2.15, color=PRIMARY_COLOR, linestyle="-", label="Production PV")
line_linky, = ax.plot([], [], linewidth=1.55, color=DINKY_COLOR, linestyle="--", label="Linky Dinky")
line_shelly_a, = ax.plot([], [], linewidth=2.05, color=SHELLY_COLOR, linestyle="-.", label=SHELLY_A_LABEL)
line_shelly_b, = ax.plot([], [], linewidth=2.20, color=SHELLY_GRID_COLOR, linestyle=":", label=SHELLY_B_LABEL)
line_grid, = ax.plot([], [], linewidth=1.55, color=DDSU_COLOR, linestyle="-", label="Réseau DDSU")
limit_ax = ax.twinx()
line_limit, = limit_ax.plot([], [], linewidth=1.40, color=LIMIT_COLOR, label="Limite DTU / référence si non lue")
# Légende permanente, hors du graphique, comme sur la page Bilan.
equipment_lines = [(line_limit, True), (line_grid, True), (line_ac, True),
                   (line_linky, equipment_enabled("linky")),
                   (line_shelly_a, equipment_enabled("shelly")),
                   (line_shelly_b, equipment_enabled("shelly"))]
for equipment_line, enabled in equipment_lines:
    equipment_line.set_visible(enabled)
main_chart_legend = ax.legend(
    [line for line, enabled in equipment_lines if enabled],
    [line.get_label() for line, enabled in equipment_lines if enabled],
    loc="upper left", bbox_to_anchor=(0.08, 0.866), bbox_transform=fig.transFigure,
    ncol=3, frameon=False, borderaxespad=0.0, fontsize=8.5, handlelength=2.6,
)

ax.set_xlabel("Date / heure")
ax.set_ylabel("Puissance (W)")
ax.set_ylim(-500, 2200)
ax.set_facecolor((1, 1, 1, 0.47))
ax.axhline(0, linewidth=1.05, color="#64748b")
injection_zone_label = ax.text(
    0.015, -35, "↓ Sous 0 W : injection vers le réseau",
    transform=ax.get_yaxis_transform(), ha="left", va="top",
    fontsize=8.2, fontweight="bold", color="#b91c1c",
    bbox=dict(boxstyle="round,pad=0.25", facecolor="#ffffff", edgecolor="#fecaca", alpha=0.70),
    zorder=6,
)
ax.grid(True, color="#cbd5e1", linewidth=0.45, alpha=0.85)
ax.spines["top"].set_visible(False)
ax.spines["right"].set_visible(False)
ax.xaxis.set_major_formatter(mdates.DateFormatter("%d/%m %H:%M"))
limit_ax.set_ylim(0, 120)
limit_ax.set_ylabel("Limite DTU (%)", color=LIMIT_COLOR)
limit_ax.tick_params(axis="y", colors=LIMIT_COLOR)
limit_ax.spines["top"].set_visible(False)
limit_ax.spines["left"].set_visible(False)

status_text = fig.text(0.08, 0.028, "Connexion au DTU...", ha="left", va="bottom", fontsize=8.3, color="#475569")
# Les cartes de tête ont été retirées visuellement ; les objets sont conservés pour l'animation Matplotlib.
live_cards = [fig.text(0, 0, "", visible=False) for _ in range(4)]
network_live_label = fig.text(
    0.71, 0.794, "Réseau Shelly\nEn attente de mesure", ha="center", va="center",
    fontsize=9, fontweight="bold", color="#334155",
    bbox=dict(boxstyle="round,pad=0.3", facecolor="white", edgecolor="#94a3b8"),
    visible=equipment_enabled("shelly"),
)


def update_network_live_label(shelly_values, measured_at):
    """La mesure réseau signée vient du canal Shelly configuré pour le réseau."""
    network_live_label.set_visible(equipment_enabled("shelly") and not showing_bilan)
    watts = finite_mobile_value(shelly_values[1]) if shelly_values is not None else None
    if watts is None:
        network_live_label.set_text("Réseau Shelly\nmesure indisponible")
        network_live_label.set_color("#64748b")
        return
    watts = round(watts)
    direction = "Injection réseau" if watts < 0 else "Achat réseau" if watts > 0 else "Échange réseau"
    network_live_label.set_text(f"{direction} : {abs(watts):.0f} W\nShelly · mesure à {measured_at:%H:%M:%S}")
    network_live_label.set_color("#b45309" if watts < 0 else "#173f8a")

# En-tête du suivi direct : il disparaît sur le bilan, qui possède son propre titre.
dashboard_title = fig.text(0.08, 0.890, f"Boîte noire Hoymiles — v{VERSION}", ha="left", va="center",
                           fontsize=16, fontweight="bold", color="#0f172a")
dashboard_subtitle = fig.text(0.08, 0.790, "Suivi de production · " + " + ".join(
    ["DTU Pro-S"] + (["Linky / Dinky"] if equipment_enabled("linky") else [])
    + (["Shelly Pro EM"] if equipment_enabled("shelly") else [])),
                               ha="left", va="center", fontsize=9, color="#475569")
dashboard_independence_notice = fig.text(
    0.08, 0.765,
    "Logiciel libre, indépendant et non affilié à EDF, Hoymiles ou S-Miles Cloud.",
    ha="left", va="center", fontsize=7.8, color="#64748b", style="italic",
)

footer_style = dict(boxstyle="round,pad=0.50", facecolor="#ffffff", edgecolor="#dbe3ef", alpha=0.92)
end_labels = [
    fig.text(0.08, 0.95, "Limite DTU —", ha="left", va="center", fontsize=10, color="#173f8a",
             bbox={**footer_style, "edgecolor": "#93c5fd"}),
    fig.text(0.29, 0.95, "Production PV —", ha="left", va="center", fontsize=10, color="#173f8a",
             bbox={**footer_style, "edgecolor": "#93c5fd"}),
    fig.text(0.50, 0.95, "Réseau DDSU —", ha="left", va="center", fontsize=10, color="#173f8a",
             bbox={**footer_style, "edgecolor": "#93c5fd"}),
    fig.text(0.71, 0.95, "Linky Dinky —", ha="left", va="center", fontsize=10, color="#173f8a",
             bbox={**footer_style, "edgecolor": "#93c5fd"}),
]

STATUS_COLORS = {
    "online": "#16a34a",
    "delayed": "#f97316",
    "offline": "#dc2626",
    "unknown": "#64748b",
}
connection_badges = [
    fig.text(0.08, 0.105, "● DTU en attente", ha="left", va="center", fontsize=8, color="white"),
    fig.text(0.34, 0.105, "● Linky/Dinky en attente", ha="left", va="center", fontsize=8, color="white"),
    fig.text(0.62, 0.105, "● Shelly en attente", ha="left", va="center", fontsize=8, color="white"),
]

def set_connection_badge(badge, state, text):
    """Met à jour un état de connexion sans masquer le fond photo."""
    badge.set_text(text)
    badge.set_bbox(dict(boxstyle="round,pad=0.25", facecolor=STATUS_COLORS[state], edgecolor="white", alpha=0.92))

set_connection_badge(connection_badges[0], "delayed", "● DTU en attente")
set_connection_badge(connection_badges[1], "delayed", "● Linky/Dinky en attente")
set_connection_badge(connection_badges[2], "delayed", "● Shelly en attente")

# Calque indÃ©pendant : le curseur reste au-dessus du fond et de l'axe secondaire.
# Curseur de lecture ajoutÃ© directement Ã  la figure : il reste toujours au premier plan.
cursor_line = Line2D([0, 0], [0, 1], transform=ax.get_xaxis_transform(), color="#0f172a",
                     linewidth=2.0, linestyle="--", visible=False, zorder=100)
cursor_dot = Line2D([], [], transform=ax.transData, linestyle="", marker="o", markersize=8,
                    color=PV_COLOR, markeredgecolor="white", markeredgewidth=1.2,
                    visible=False, zorder=101)
fig.add_artist(cursor_line)
fig.add_artist(cursor_dot)
cursor_time_text = TextArea("", textprops=dict(fontsize=8.8, color="#0f172a"))
cursor_limit_text = TextArea("", textprops=dict(fontsize=8.8, color=LIMIT_COLOR))
cursor_ddsu_text = TextArea("", textprops=dict(fontsize=8.8, color=DDSU_COLOR))
cursor_pv_text = TextArea("", textprops=dict(fontsize=8.8, color=PRIMARY_COLOR))
cursor_dinky_text = TextArea("", textprops=dict(fontsize=8.8, color=DINKY_COLOR))
cursor_shelly_production_text = TextArea("", textprops=dict(fontsize=8.8, color=SHELLY_COLOR))
cursor_shelly_grid_text = TextArea("", textprops=dict(fontsize=8.8, color=SHELLY_GRID_COLOR))
cursor_note_text = TextArea("", textprops=dict(fontsize=8.2, color="#475569"))
cursor_content = VPacker(
    children=([cursor_time_text, cursor_limit_text, cursor_ddsu_text, cursor_pv_text]
              + ([cursor_dinky_text] if equipment_enabled("linky") else [])
              + ([cursor_shelly_production_text, cursor_shelly_grid_text] if equipment_enabled("shelly") else [])
              + ([cursor_note_text] if equipment_enabled("linky") and equipment_enabled("shelly") else [])),
    align="left", pad=0, sep=1,
)
cursor_box = AnnotationBbox(
    cursor_content, (0, 0), xycoords=fig.transFigure, box_alignment=(0, 1),
    frameon=True, pad=0.45, visible=False,
    bboxprops=dict(boxstyle="round,pad=0.25", facecolor="#ffffff", edgecolor="#0f172a", alpha=0.96),
    annotation_clip=False, zorder=102,
)
fig.add_artist(cursor_box)
bilan_cursor_data = {"labels": [], "production": [], "hc": [], "hp": [], "subscription": []}
comparison_cursor_data = {"labels": [], "production": [], "ddsu": [], "linky": []}
last_main_cursor_index = None
last_bilan_cursor_key = None
bilan_cursor_box = fig.text(
    0, 0, "", transform=fig.transFigure, fontsize=9, ha="left", va="top", visible=False,
    bbox=dict(boxstyle="round,pad=0.45", facecolor="#ffffff", edgecolor="#0f172a", alpha=0.76), zorder=103,
)


def show_cursor(index):
    global last_main_cursor_index
    """Place la barre pointillÃ©e et la boÃ®te de valeurs sur une mesure."""
    if not times:
        return
    index = max(0, min(index, len(times) - 1))
    if (last_main_cursor_index == index and cursor_line.get_visible()
            and cursor_dot.get_visible() and cursor_box.get_visible()):
        return
    x_values = mdates.date2num(times)
    point_time = times[index]
    production = ac_power[index]
    grid = grid_power[index]
    limit = safe_dtu_limit_pct(power_limit[index])
    linky = linky_power[index]
    shelly_a = shelly_a_power[index]
    shelly_b = shelly_b_power[index]
    production_text = "— (DTU indisponible)" if production != production else f"{production:.0f} W"
    grid_text = "— (mesure DDSU absente)" if grid != grid else f"{grid:+.0f} W"
    linky_text = "—" if linky != linky else f"{linky:.0f} W"
    shelly_a_text = "—" if shelly_a != shelly_a else f"{shelly_a:+.0f} W"
    shelly_b_text = "—" if shelly_b != shelly_b else f"{shelly_b:+.0f} W"

    point_x = mdates.date2num(point_time)
    cursor_line.set_xdata([point_x, point_x])
    cursor_line.set_visible(True)
    cursor_dot.set_data([point_x], [production])
    cursor_dot.set_visible(production == production)
    top_x, _ = fig.transFigure.inverted().transform(
        ax.transData.transform((point_x, ax.get_ylim()[1]))
    )
    axes_center_x = (ax.get_position().x0 + ax.get_position().x1) / 2
    if top_x >= axes_center_x:
        cursor_position = (top_x - 0.008, 0.735)
        cursor_box._box_alignment = (1, 1)
    else:
        cursor_position = (top_x + 0.008, 0.735)
        cursor_box._box_alignment = (0, 1)
    cursor_box.xy = cursor_position
    cursor_box.xybox = cursor_position
    cursor_time_text.set_text(f"{point_time:%d/%m/%Y %H:%M:%S}")
    cursor_limit_text.set_text(f"Limite DTU  {limit:.0f} %")
    cursor_ddsu_text.set_text(f"Réseau DTU / DDSU  {grid_text}")
    cursor_pv_text.set_text(f"Production PV  {production_text}")
    cursor_dinky_text.set_text(f"Réseau EDF — mesure Dinky  {linky_text}")
    cursor_shelly_production_text.set_text(f"{SHELLY_A_LABEL}  {shelly_a_text}")
    cursor_shelly_grid_text.set_text(f"{SHELLY_B_LABEL}  {shelly_b_text}")
    cursor_note_text.set_text(
        "Dinky et Shelly : deux mesures du réseau à comparer, jamais à additionner."
    )
    cursor_box.set_visible(True)
    last_main_cursor_index = index
    fig.canvas.draw_idle()


def move_cursor(event):
    global last_main_cursor_index
    """Affiche les mesures de la date la plus proche du curseur de la souris."""
    if showing_bilan:
        if showing_comparison:
            move_comparison_cursor(event.x, event.y)
        else:
            move_bilan_cursor(event.x, event.y)
        return
    if not times or event.x is None or event.y is None:
        return
    if not ax.bbox.contains(event.x, event.y):
        if cursor_line.get_visible() or cursor_dot.get_visible() or cursor_box.get_visible():
            cursor_line.set_visible(False)
            cursor_dot.set_visible(False)
            cursor_box.set_visible(False)
            last_main_cursor_index = None
            fig.canvas.draw_idle()
        return
    xdata = ax.transData.inverted().transform((event.x, event.y))[0]
    x_values = mdates.date2num(times)
    index = bisect_left(x_values, xdata)
    if index >= len(x_values):
        index = len(x_values) - 1
    elif index > 0 and abs(x_values[index - 1] - xdata) < abs(x_values[index] - xdata):
        index -= 1
    show_cursor(index)


fig.canvas.mpl_connect("motion_notify_event", move_cursor)

ddsu_modbus_status = "lecture non effectuée"
dtu_modbus_lock = threading.RLock()
ddsu_watchdog = DdsuWatchdog()
dtu_generation_watchdog = DtuGenerationWatchdog()
last_ddsu_reference_grid_w = None


def read_ddsu_modbus(host):
    """DTU-Pro/Pro-S REV1.2 : FC04 uniquement, aucune écriture.

    Les puissances restent brutes : la notice indique uint32 / 0,01 kW,
    sans convention de signe et les valeurs hors ligne peuvent être anciennes.
    """
    from pymodbus.client import ModbusTcpClient
    result = {"status": "lecture indisponible", "power_w": None}
    try:
        with ModbusTcpClient(host, port=502, timeout=2, retries=0) as client:
            def read(address, count):
                reply = client.read_input_registers(address, count=count, device_id=1)
                if reply.isError() or len(reply.registers) != count:
                    raise RuntimeError(f"FC04 {address:#06x}: {reply}")
                return reply.registers
            info = read(0x3000, 5)
            result["device_registers"] = info
            if info[3] == 0:
                result["status"] = "aucun compteur déclaré"
                return result
            raw = read(0x3160, 48)
            result["meter_registers"] = raw
            result["meter_serial"] = "".join(f"{v:04X}" for v in raw[:3])
            result["status_register"] = raw[47]
            # Ce code est non documenté et peut changer avec le firmware. Il
            # ne doit jamais, à lui seul, conclure que le DDSU est hors ligne.
            result["status"] = "réponse compteur reçue — statut interne non interprété"
    except Exception as exc:
        result["error"] = str(exc)
    return result


def _hoymiles_wifi_command(host):
    """Construit une lecture locale du DTU en gardant la bonne interface source."""
    startupinfo = None
    creationflags = 0
    if hasattr(subprocess, "STARTUPINFO"):
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    executable_dir = Path(sys.executable).resolve().parent
    project_venv_dir = Path(__file__).resolve().parent / ".venv" / "bin"
    cli_candidates = (
        project_venv_dir / "hoymiles-wifi",
        Path(__file__).resolve().parent / "venv" / "bin" / "hoymiles-wifi",
        executable_dir / "hoymiles-wifi",
        executable_dir / "hoymiles-wifi.exe",
    )
    hoymiles_cli = next((str(candidate) for candidate in cli_candidates if candidate.exists()), "hoymiles-wifi")
    local_addr = str(CONFIG.get("dtu_wifi_local_addr", "")).strip()
    if not local_addr:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.connect((host, 9))
                local_addr = str(probe.getsockname()[0])
        except OSError:
            local_addr = ""
    command = [hoymiles_cli, "--host", host]
    if local_addr:
        command.extend(["--local_addr", local_addr])
    command.extend(["--timeout", "8", "--as-json", "--disable-interactive", "get-real-data-new"])
    return command, startupinfo, creationflags


def _panel_rows_from_dtu_payload(payload):
    """Convertit la télémétrie PV documentée par le DTU en cartes lisibles."""
    rows = []
    for entry in payload.get("pvData") or []:
        if not isinstance(entry, dict):
            continue
        try:
            port = int(entry.get("portNumber"))
            voltage = float(entry.get("voltage")) / 10.0
            # Le DTU fournit ici les unités brutes : tension en 0,1 V,
            # courant en 0,01 A et puissance en 0,1 W. La puissance totale
            # (``dtuPower``) est déjà traitée avec le même facteur plus bas.
            current = float(entry.get("current")) / 100.0
            power = float(entry.get("power")) / 10.0
        except (TypeError, ValueError):
            continue
        if 1 <= port <= 4 and voltage >= 0 and current >= 0 and power >= 0:
            rows.append({"port": port, "voltage_v": round(voltage, 1),
                         "current_a": round(current, 2), "power_w": round(power, 1)})
    rows.sort(key=lambda row: row["port"])
    return rows


def refresh_dtu_wifi_panels(force=False):
    """Lit les quatre panneaux en Modbus, sans envoyer de consigne."""
    global last_dtu_wifi_panels, last_dtu_wifi_panel_attempt
    now = monotonic()
    if (not force and last_dtu_modbus_success_at
            and now - last_dtu_modbus_success_at < DTU_PANEL_AFTER_MODBUS_DELAY_S):
        return dict(last_dtu_wifi_panels)
    if not force and now - last_dtu_wifi_panel_attempt < DTU_PANEL_REFRESH_INTERVAL_S:
        return dict(last_dtu_wifi_panels)
    last_dtu_wifi_panel_attempt = now
    host = str(CONFIG.get("dtu_modbus_host", "")).strip()
    if not host:
        return dict(last_dtu_wifi_panels)
    try:
        reader = DtuControl(host, lock=dtu_modbus_lock)
        values = reader.transaction(4, 0x38F5, 12)
        if len(values) != 12 or any(not isinstance(v, int) or v < 0 or v >= 65535 for v in values):
            raise ValueError("registres panneaux incomplets")
        panels = [{"port": i + 1, "voltage_v": values[3*i] / 10.0,
                   "current_a": values[3*i+1] / 100.0,
                   "power_w": values[3*i+2] / 10.0} for i in range(4)]
        last_dtu_wifi_panels = {"state": "online", "timestamp": datetime.now().timestamp(),
                                "panels": panels,
                                "power_w": round(sum(p["power_w"] for p in panels), 1),
                                "source": "modbus_tcp"}
    except Exception as exc:
        previous = dict(last_dtu_wifi_panels)
        previous["last_error"] = type(exc).__name__
        last_dtu_wifi_panels = previous
    return dict(last_dtu_wifi_panels)


def read_dtu():
    """Lecture DTU : Modbus LAN prioritaire, Wi-Fi direct uniquement en secours.

    Le DTU est déjà joint en Modbus par le nano-routeur. Le solliciter aussi
    trop souvent n'apporte aucune mesure supplémentaire et fragilise sa pile
    réseau. La mesure reçue est donc conservée cinq minutes ; le secours
    Wi-Fi suit la même cadence en cas de panne Modbus.
    """
    global HOST, last_dtu_wifi_fallback_attempt
    global last_dtu_payload, last_dtu_poll_attempt, last_dtu_poll_error, last_dtu_modbus_success_at
    now = monotonic()
    # Une seule lecture réelle toutes les cinq minutes. Les appels
    # intermédiaires (interface web, graphique, régulation) reçoivent une
    # copie explicitement marquée comme mise en cache : ils ne touchent donc
    # jamais au DTU.
    if last_dtu_payload is not None and now - last_dtu_poll_attempt < DTU_MODBUS_POLL_INTERVAL_S:
        cached = dict(last_dtu_payload)
        cached["_cached"] = True
        if last_dtu_poll_error:
            cached["_cached_after_error"] = last_dtu_poll_error
        return cached

    last_dtu_poll_attempt = now

    def remember(payload):
        """Mémorise uniquement une réponse DTU complète et réellement reçue."""
        global last_dtu_payload, last_dtu_poll_error, last_dtu_modbus_success_at
        saved = dict(payload)
        saved.pop("_cached", None)
        saved.pop("_cached_after_error", None)
        last_dtu_payload = saved
        last_dtu_poll_error = ""
        if saved.get("_source") == "modbus_tcp":
            last_dtu_modbus_success_at = now
        return dict(saved)

    # Le nano-routeur rend le Modbus du DTU accessible depuis le LAN. Cette
    # voie est la référence pour les quatre panneaux maison ; elle évite toute
    # interrogation Wi-Fi directe pendant le fonctionnement normal.
    modbus_host = str(CONFIG.get("dtu_modbus_host", DEFAULT_DTU_MODBUS_HOST)).strip()
    if modbus_host and HoymilesModbusTCP is not None:
        with dtu_modbus_lock:
            try:
                plant = HoymilesModbusTCP(modbus_host, port=502, unit_id=1).plant_data
                global ddsu_modbus_status
                ddsu = read_ddsu_modbus(modbus_host)
                ddsu_modbus_status = ddsu_watchdog.observe(
                    ddsu, reference_grid_w=last_ddsu_reference_grid_w
                )["message"]
                return remember({
                    "_source": "modbus_tcp",
                    "_modbus_pv_w": float(plant.pv_power),
                    "sgsData": [{"activePower": int(round(float(plant.pv_power) * 10)), "powerLimit": 0}],
                    "meterData": [{}],
                    "_ddsu_modbus": ddsu,
                })
            except Exception as exc:
                modbus_error = f"Modbus TCP {modbus_host}: {exc}"
    else:
        modbus_error = ""

    # En secours seulement : ne pas relancer le point d'accès du DTU chaque
    # minute lorsqu'il est déjà indisponible. Une nouvelle tentative après
    # cinq minutes suffit à constater un retour, comme S-Cloud.
    remaining = DTU_WIFI_FALLBACK_INTERVAL_S - (now - last_dtu_wifi_fallback_attempt)
    if last_dtu_wifi_fallback_attempt and remaining > 0:
        detail = f"secours Wi-Fi DTU différé {int(remaining)} s"
        raise RuntimeError(f"{modbus_error} | {detail}" if modbus_error else detail)
    last_dtu_wifi_fallback_attempt = now

    hosts = []
    for host in (HOST,):
        if host and host not in hosts:
            hosts.append(host)

    errors = []
    for host in hosts:
        # hoymiles-wifi doit envoyer ses paquets depuis l'interface qui atteint
        # le DTU. C'est indispensable quand le Raspberry a simultanément le
        # LAN Livebox et le Wi-Fi direct du DTU.
        cmd, startupinfo, creationflags = _hoymiles_wifi_command(host)
        try:
            # Le DTU peut demander quelques secondes pour réveiller la session
            # radio. Le client interne attend déjà 8 s : 20 s évite que Python
            # coupe une lecture qui allait aboutir.
            # Ne jamais démarrer une lecture Wi-Fi pendant une transaction
            # Modbus ou une lecture détaillée demandée par le tableau web.
            with dtu_modbus_lock:
                result = subprocess.run(
                    cmd, capture_output=True, text=True, timeout=20,
                    startupinfo=startupinfo, creationflags=creationflags
                )
            text = result.stdout.strip()
            if not text:
                raise RuntimeError(result.stderr.strip() or "Aucune réponse")
            data = json.loads(text)
            if "error" in data:
                raise RuntimeError(str(data["error"]))
            if "sgsData" not in data or "meterData" not in data:
                raise RuntimeError("Réponse DTU incomplète")
            HOST = host
            return remember(data)
        except Exception as e:
            errors.append(f"{host}: {e}")
    if modbus_error:
        errors.insert(0, modbus_error)
    last_dtu_poll_error = " | ".join(errors)
    raise RuntimeError(last_dtu_poll_error)

def reconnect_dtu_wifi():
    """Reconnecte uniquement l'adaptateur Wi-Fi réservé au DTU sous Windows."""
    cfg = CONFIG.get("dtu_wifi_recovery", {})
    if sys.platform != "win32" or not cfg.get("enabled"):
        return "reconnexion Wi-Fi DTU désactivée"
    interface = str(cfg.get("interface", "")).strip()
    profile = str(cfg.get("profile", "")).strip()
    if not interface or not profile:
        return "reconnexion Wi-Fi DTU non configurée"
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        # Cette commande ne cible que « Wi-Fi 4 » : le Wi-Fi Livebox/Dinky
        # reste connecté pendant toute l'opération.
        subprocess.run(
            ["netsh", "wlan", "disconnect", f"interface={interface}"],
            capture_output=True, text=True, timeout=12, creationflags=creationflags,
        )
        sleep(2)
        result = subprocess.run(
            ["netsh", "wlan", "connect", f"name={profile}", f"interface={interface}"],
            capture_output=True, text=True, timeout=15, creationflags=creationflags,
        )
        detail = (result.stdout or result.stderr or "commande envoyée").strip().replace("\n", " ")
        if result.returncode != 0:
            raise RuntimeError(detail)
        return f"Alfa AWUS036NHA reconnecté au profil {profile} ({detail[:90]})"
    except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
        return f"reconnexion Alfa AWUS036NHA impossible : {exc}"

def record_dtu_wifi_recovery(message):
    try:
        with DTU_WIFI_RECOVERY_LOG.open("a", encoding="utf-8") as log:
            log.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}; {message}\n")
    except OSError:
        pass

def read_linky_tcp():
    cfg = CONFIG.get("linky", {})
    if not cfg.get("enabled"):
        return None, "en attente du module TIC"
    host = str(cfg.get("host", "")).strip()
    port = int(cfg.get("port", 0) or 0)
    if not host or not port:
        return None, "configuration TCP incomplète"
    try:
        with socket.create_connection((host, port), timeout=float(cfg.get("timeout_s", 2))) as s:
            raw = s.recv(4096).decode("utf-8", errors="ignore").strip()
        # V5 prépare la connexion. Le décodage exact sera adapté au protocole du module reçu.
        try:
            obj = json.loads(raw)
            for key in ("power", "power_w", "linky_w", "sinsts"):
                if key in obj:
                    return float(obj[key]), "connecté"
        except Exception:
            pass
        return None, "TCP connecté — format TIC à régler"
    except Exception as e:
        return None, f"hors ligne ({e})"


def read_linky_dinky_http():
    """Lit la puissance active du Denky D4 / Tasmota par son API JSON locale."""
    cfg = CONFIG.get("linky", {})
    host = str(cfg.get("host", "")).strip()
    port = int(cfg.get("port", 80) or 80)
    if not host:
        return None, "configuration Dinky incomplète"

    # Commande Tasmota en lecture seule : elle retourne StatusSNS.ENERGY.
    command = str(cfg.get("path", "") or "Status 8")
    url = f"http://{host}:{port}/cm?cmnd={quote(command)}"
    last_error = None
    for attempt in range(2):
        try:
            with urlopen(url, timeout=float(cfg.get("timeout_s", 2))) as response:
                obj = json.loads(response.read().decode("utf-8"))
            energy = obj.get("StatusSNS", {}).get("ENERGY", {})
            if "Power" not in energy:
                raise RuntimeError("champ StatusSNS.ENERGY.Power absent")
            return float(energy["Power"]), "Dinky connecté"
        except (OSError, URLError, ValueError, json.JSONDecodeError, RuntimeError) as e:
            last_error = e
            if attempt == 0:
                sleep(0.25)
    return None, f"Dinky hors ligne ({last_error})"

def read_dinky_energy_indexes():
    """Lit les index Linky HC/HP affichés par le firmware Téléinfo du Dinky."""
    cfg = CONFIG.get("linky", {})
    host = str(cfg.get("host", "")).strip()
    port = int(cfg.get("port", 80) or 80)
    if not host:
        return None, "configuration Dinky incomplète"
    url = f"http://{host}:{port}/?m=1"
    try:
        with urlopen(url, timeout=float(cfg.get("timeout_s", 2))) as response:
            page = response.read().decode("utf-8", errors="replace")
        def extract(label):
            match = re.search(rf"{label}</div>\s*<div class='tic36r'>([0-9.,]+)", page)
            if not match:
                raise RuntimeError(f"index {label} absent de la page Téléinfo")
            return float(match.group(1).replace(",", "."))
        return {"hc": extract("Creuses"), "hp": extract("Pleines")}, "index HC/HP lu"
    except (OSError, URLError, ValueError, RuntimeError) as e:
        return None, f"index Dinky indisponible ({e})"

def read_dinky_history_uncached(period, labels):
    """Lit les barres HC/HP déjà mémorisées par le Dinky, en kWh.

    Le DDSU reste affiché sur le suivi de production, mais il n'est pas une
    source suffisamment fiable pour le bilan d'achat EDF. Cette lecture utilise
    exclusivement l'historique Téléinfo du compteur Linky fourni par le Dinky.
    """
    period_code = {"semaine": 1, "mois": 2, "annee": 3}.get(period)
    if period_code is None:
        return None
    cfg = CONFIG.get("linky", {})
    host = str(cfg.get("host", "")).strip()
    port = int(cfg.get("port", 80) or 80)
    if not host:
        return None
    try:
        url = f"http://{host}:{port}/histo?period={period_code}"
        with urlopen(url, timeout=float(cfg.get("timeout_s", 2))) as response:
            page = response.read().decode("utf-8", errors="replace")
        ticks = [(float(x), text.strip()) for x, text in re.findall(
            r"<text class='time' x=([0-9.]+)[^>]*>([^<]+)</text>", page
        )]
        if not ticks:
            return None
        hc, hp = [0.0] * len(labels), [0.0] * len(labels)
        bars = re.findall(
            r"<rect class='c([01])' x=([0-9.]+)[^>]*width=([0-9.]+)[^>]*><title>([0-9.]+)</title>",
            page,
        )
        for kind, x, width, wh in bars:
            center = float(x) + float(width) / 2
            tick_index = min(range(len(ticks)), key=lambda pos: abs(ticks[pos][0] - center))
            text = ticks[tick_index][1]
            if period == "semaine":
                # Le Dinky retourne déjà les sept barres dans l'ordre du temps.
                # On les aligne sur la même fenêtre glissante que la production PV.
                index = tick_index
            elif period == "mois":
                index = int(text) - 1 if text.isdigit() else None
            else:
                lookup = {"Jan": 0, "Fev": 1, "Mar": 2, "Avr": 3, "Mai": 4, "Jun": 5,
                          "Jul": 6, "Aut": 7, "Sep": 8, "Oct": 9, "Nov": 10, "Dec": 11}
                index = lookup.get(text[:3])
            if index is None or not 0 <= index < len(labels):
                continue
            if kind == "0":
                hc[index] += float(wh) / 1000
            else:
                hp[index] += float(wh) / 1000
        return hc, hp
    except (OSError, URLError, ValueError, RuntimeError):
        return None


# Les pages de bilan et de comparaison peuvent demander plusieurs fois le même
# historique au Dinky pendant un redessin. Ce cache évite des requêtes HTTP
# identiques et rend les boutons immédiatement réactifs, sans changer les données.
DINKY_HISTORY_CACHE_TTL_S = 90
dinky_history_cache = {}


def read_dinky_history(period, labels):
    key = (period, tuple(labels))
    cached = dinky_history_cache.get(key)
    now_tick = monotonic()
    if cached is not None and now_tick - cached[0] < DINKY_HISTORY_CACHE_TTL_S:
        hc, hp = cached[1]
        return list(hc), list(hp)
    result = read_dinky_history_uncached(period, labels)
    if result is None:
        return None
    hc, hp = result
    dinky_history_cache[key] = (now_tick, (list(hc), list(hp)))
    return list(hc), list(hp)

def append_linky_energy_indexes(when, indexes):
    """Conserve les index cumulés séparément sans modifier l'historique V6.2."""
    if not isinstance(indexes, dict):
        return
    hc = float(indexes["hc"])
    hp = float(indexes["hp"])
    if linky_hc_index and linky_hc_index[-1][0] == when:
        return
    linky_hc_index.append((when, hc))
    linky_hp_index.append((when, hp))
    with LINKY_INDEX_FILE.open("a", newline="", encoding="utf-8") as f:
        csv.writer(f).writerow([when.strftime("%Y-%m-%d %H:%M:%S"), f"{hc:.3f}", f"{hp:.3f}"])


def read_linky():
    """Conserve le protocole TCP existant et ajoute l'API HTTP du Dinky."""
    cfg = CONFIG.get("linky", {})
    if not cfg.get("enabled"):
        return None, "en attente du module TIC"
    mode = str(cfg.get("mode", "tcp")).lower()
    if mode in ("dinky_http", "tasmota_http"):
        return read_linky_dinky_http()
    if mode == "tcp":
        return read_linky_tcp()
    return None, f"mode Linky inconnu ({mode})"


def read_shelly_pro_em():
    """Lit les deux canaux du Shelly Pro EM via l'API RPC Gen2, sans écriture.

    ``EM1.GetStatus`` contient la puissance instantanée signée ``act_power``.
    La valeur est conservée telle quelle, sauf pour la pince A lorsque
    l'utilisateur a explicitement validé son inversion dans Équipements.
    """
    cfg = CONFIG.get("shelly", {})
    if not cfg.get("enabled"):
        return None, "Shelly désactivé"
    host = str(cfg.get("host", "")).strip()
    port = int(cfg.get("port", 80) or 80)
    if not host:
        return None, "configuration Shelly incomplète"
    timeout_s = float(cfg.get("timeout_s", 2) or 2)
    values = []
    try:
        for channel in (0, 1):
            url = f"http://{host}:{port}/rpc/EM1.GetStatus?id={channel}"
            with urlopen(url, timeout=timeout_s) as response:
                status = json.loads(response.read().decode("utf-8"))
            if "act_power" not in status:
                raise RuntimeError(f"puissance absente pour la pince {channel + 1}")
            value = float(status["act_power"])
            if channel == 0 and cfg.get("pv_reverse", False):
                value *= -1
            values.append(value)
        return tuple(values), "Shelly Pro EM connecté"
    except (OSError, URLError, ValueError, json.JSONDecodeError, RuntimeError) as exc:
        return None, f"Shelly hors ligne ({exc})"

def visible_plot_indexes():
    """Limite le nombre de points dessinés, sans supprimer une mesure de l'historique."""
    count = len(times)
    if not count:
        return []
    view = globals().get("history_view", "direct")
    end = times[-1]
    if view == "direct":
        start_index = bisect_left(times, end - timedelta(hours=DIRECT_WINDOW_HOURS))
    elif view == "24h":
        start_index = bisect_left(times, end - timedelta(hours=24))
    elif view == "hier":
        yesterday_end = end.replace(hour=0, minute=0, second=0, microsecond=0)
        start_index = bisect_left(times, yesterday_end - timedelta(days=1))
        count = bisect_left(times, yesterday_end)
    else:
        start_index = 0
    indexes = list(range(start_index, count))
    if len(indexes) <= MAX_VISIBLE_POINTS:
        return indexes
    # Préserve les extrêmes de chaque série au lieu de prélever un point
    # arbitraire tous les N relevés (aliasing sur les longues périodes).
    series = (ac_power, grid_power, power_limit, linky_power,
              shelly_a_power, shelly_b_power)
    bucket_size = max(1, math.ceil(len(indexes) / MAX_VISIBLE_POINTS))
    selected = set()
    for offset in range(0, len(indexes), bucket_size):
        bucket = indexes[offset:offset + bucket_size]
        selected.update((bucket[0], bucket[-1]))
        for values in series:
            valid = [i for i in bucket if math.isfinite(values[i])]
            if valid:
                selected.update((valid[0], valid[-1],
                                 min(valid, key=lambda i: values[i]),
                                 max(valid, key=lambda i: values[i])))
    return sorted(selected)



def series_with_visible_gaps(indexes, values):
    """Insère des NaN lorsque l'historique contient un vrai trou de collecte."""
    if not indexes:
        return [], []
    threshold_s = max(180.0, (INTERVAL_MS / 1000.0) * 2.5)
    gap_prefix = [0]
    for position in range(1, len(times)):
        is_gap = (times[position] - times[position - 1]).total_seconds() > threshold_s
        gap_prefix.append(gap_prefix[-1] + int(is_gap))

    plotted_times = []
    plotted_values = []
    previous_index = None
    for index in indexes:
        if previous_index is not None and gap_prefix[index] > gap_prefix[previous_index]:
            midpoint = times[previous_index] + (times[index] - times[previous_index]) / 2
            plotted_times.append(midpoint)
            plotted_values.append(float("nan"))
        plotted_times.append(times[index])
        plotted_values.append(values[index])
        previous_index = index
    return plotted_times, plotted_values


def update_power_axis_limits(indexes):
    """Agrandit l'axe pour que les fortes injections restent entièrement visibles."""
    visible_values = []
    for values in ([ac_power, grid_power]
                   + ([linky_power] if equipment_enabled("linky") else [])
                   + ([shelly_a_power, shelly_b_power] if equipment_enabled("shelly") else [])):
        visible_values.extend(values[index] for index in indexes if values[index] == values[index])
    if not visible_values:
        ax.set_ylim(-500, 2200)
        return
    minimum = min(visible_values)
    maximum = max(visible_values)
    lower = -500
    upper = 2200
    if minimum < -450:
        lower = -250 * math.ceil(abs(minimum) * 1.12 / 250)
    if maximum > 2100:
        upper = 250 * math.ceil(maximum * 1.08 / 250)
    ax.set_ylim(lower, upper)


def redraw():
    # Le service web invisible n'a aucun graphique de bureau à produire.
    # Avec le backend Agg, dessiner l'historique complet peut dépasser la
    # surface raster maximale et arrêter entièrement le serveur HTTP.
    if WEB_ONLY:
        return
    indexes = visible_plot_indexes()
    for line, values in (
        (line_ac, ac_power),
        (line_grid, grid_power),
        (line_limit, power_limit),
        (line_linky, linky_power),
        (line_shelly_a, shelly_a_power),
        (line_shelly_b, shelly_b_power),
    ):
        plotted_times, plotted_values = series_with_visible_gaps(indexes, values)
        line.set_data(plotted_times, plotted_values)
    update_power_axis_limits(indexes)
    if times and not showing_bilan:
        show_cursor(len(times) - 1)
    if showing_bilan:
        if showing_comparison:
            draw_hoymiles_comparison()
        else:
            draw_bilan()

def update_end_labels():
    """Affiche les valeurs à droite en évitant le chevauchement."""
    if not times:
        return
    linky = linky_power[-1]
    linky_txt = "—" if linky != linky else f"{linky:.0f} W"
    pv = ac_power[-1]
    pv_txt = "— indisponible" if pv != pv else f"{pv:.0f} W"
    grid = grid_power[-1]
    grid_txt = "— indisponible" if grid != grid else f"{grid:+.0f} W"
    end_labels[0].set_text(f"Limite DTU  {safe_dtu_limit_pct(power_limit[-1]):.0f} %")
    end_labels[1].set_text(f"Production PV  {pv_txt}")
    end_labels[2].set_text(f"Réseau DDSU  {grid_txt}")
    end_labels[3].set_text(f"Linky Dinky  {linky_txt}")
    return

    series = [
        (ac_power, "Production PV"),
        (grid_power, "DDSU"),
        (power_limit, "Consigne"),
        (linky_power, "Linky"),
    ]
    visible = []
    for ann, (values, name) in zip(end_labels, series):
        val = values[-1]
        if val != val:
            ann.set_text("")
            continue
        visible.append([ann, float(val), name])

    visible.sort(key=lambda x: x[1])
    # Les petites puissances (0 / DDSU / consigne) restent lisibles à droite.
    min_gap = 120.0
    for i in range(1, len(visible)):
        if visible[i][1] - visible[i-1][1] < min_gap:
            visible[i][1] = visible[i-1][1] + min_gap

    for ann, display_y, name in visible:
        original = next(values[-1] for values, n in series if n == name)
        ann.xy = (times[-1], display_y)
        ann.set_text(f"{name} {original:.0f} W")

def choose_export_date_range():
    """Propose les jours réellement présents dans l'historique."""
    available_dates = sorted({when.strftime("%Y-%m-%d") for when in times})
    if not available_dates:
        raise RuntimeError("aucune date disponible dans l'historique")

    parent = dialog_parent()
    if parent is None:
        start = simpledialog.askstring("Période d'export", "Date de début (AAAA-MM-JJ) :")
        end = simpledialog.askstring("Période d'export", "Date de fin (AAAA-MM-JJ) :")
        return (start, end) if start and end else None

    result = {"range": None}
    dialog = tk.Toplevel(parent)
    dialog.title("Période de l'export historique")
    dialog.resizable(False, False)
    dialog.transient(parent)
    tk.Label(dialog, text="Date de début :").grid(row=0, column=0, padx=14, pady=(14, 7), sticky="w")
    tk.Label(dialog, text="Date de fin :").grid(row=1, column=0, padx=14, pady=7, sticky="w")
    start_value = tk.StringVar(value=available_dates[0])
    end_value = tk.StringVar(value=available_dates[-1])
    start_box = ttk.Combobox(dialog, textvariable=start_value, values=available_dates, state="readonly", width=15)
    end_box = ttk.Combobox(dialog, textvariable=end_value, values=available_dates, state="readonly", width=15)
    start_box.grid(row=0, column=1, padx=(0, 14), pady=(14, 7))
    end_box.grid(row=1, column=1, padx=(0, 14), pady=7)

    def confirm():
        if start_value.get() > end_value.get():
            messagebox.showwarning("Période invalide", "La date de début doit précéder la date de fin.", parent=dialog)
            return
        result["range"] = (start_value.get(), end_value.get())
        dialog.destroy()

    buttons = tk.Frame(dialog)
    buttons.grid(row=2, column=0, columnspan=2, pady=(9, 14))
    tk.Button(buttons, text="Exporter", width=12, command=confirm).pack(side="left", padx=5)
    tk.Button(buttons, text="Annuler", width=12, command=dialog.destroy).pack(side="left", padx=5)
    dialog.protocol("WM_DELETE_WINDOW", dialog.destroy)
    start_box.focus_set()
    dialog.grab_set()
    dialog.wait_window()
    return result["range"]


def export_history(event=None):
    """Exporte uniquement la période choisie de l'historique."""
    try:
        if not CSV_FILE.exists() or CSV_FILE.stat().st_size == 0:
            raise RuntimeError("aucun historique à exporter")

        selected_period = choose_export_date_range()
        if selected_period is None:
            status_text.set_text("Export annulé")
            fig.canvas.draw_idle()
            return
        start_date, end_date = selected_period
        try:
            datetime.strptime(start_date, "%Y-%m-%d")
            datetime.strptime(end_date, "%Y-%m-%d")
        except ValueError:
            raise RuntimeError("dates attendues au format AAAA-MM-JJ")
        if start_date > end_date:
            raise RuntimeError("la date de début doit précéder la date de fin")
        default_name = f"hoymiles_historique_{start_date.replace('-', '')}_au_{end_date.replace('-', '')}.csv"
        desktop = Path.home() / "Desktop"
        initial_dir = desktop if desktop.exists() else BASE / "Exports"
        parent = dialog_parent()
        selected_dir = filedialog.askdirectory(
            parent=parent,
            title="Choisir le dossier d'export de l'historique",
            initialdir=str(initial_dir),
        )
        if not selected_dir:
            status_text.set_text("Export annulé")
            fig.canvas.draw_idle()
            return
        export_dir = Path(selected_dir)
        destination = export_dir / default_name
        # Le journal interne utilise la virgule (format Python standard). Pour
        # LibreOffice / Excel en français, l'export public utilise le point-
        # virgule et un BOM UTF-8 : les cinq colonnes s'ouvrent alors seules.
        with CSV_FILE.open("r", newline="", encoding="utf-8") as source, \
                destination.open("w", newline="", encoding="utf-8-sig") as target:
            reader = csv.DictReader(source)
            fields = [
                "date", "heure", "production_ac_w", "reseau_ddsu_w", "consigne_w",
                "consommation_edf_w", "shelly_a_w", "shelly_b_w",
            ]
            writer = csv.DictWriter(target, fieldnames=fields, delimiter=";")
            writer.writeheader()
            exported_count = 0
            for row in reader:
                date_heure = row.get("date_heure", "").split(" ", 1)
                row_date = date_heure[0] if date_heure else ""
                if not start_date <= row_date <= end_date:
                    continue
                writer.writerow({
                    "date": row_date,
                    "heure": date_heure[1] if len(date_heure) > 1 else "",
                    "production_ac_w": row.get("production_ac_w", ""),
                    "reseau_ddsu_w": row.get("reseau_ddsu_w", ""),
                    "consigne_w": row.get("consigne_w", ""),
                    "consommation_edf_w": row.get("linky_w", ""),
                    "shelly_a_w": row.get("shelly_a_w", ""),
                    "shelly_b_w": row.get("shelly_b_w", ""),
                })
                exported_count += 1
        # Le CSV conserve volontairement ses colonnes de mesures, afin qu'il
        # reste directement importable dans Excel et LibreOffice. La demande
        # SAV est fournie dans un fichier compagnon daté, dans le même dossier.
        sav_note = export_dir / f"{destination.stem}_demande_sav_hoymiles.txt"
        sav_note.write_text(
            "DEMANDE D'ANALYSE — BOÎTE NOIRE HOYMILES\n\n"
            + SAV_CONFIRMATION_REQUEST + "\n\n"
            + f"Période exportée : {start_date} au {end_date}\n"
            + f"Nombre de mesures : {exported_count}\n"
            + f"Export généré le : {datetime.now():%d/%m/%Y %H:%M:%S}\n"
            + f"Version du logiciel : {VERSION}\n",
            encoding="utf-8",
        )
        status_text.set_text(f"Export {start_date} au {end_date} : {exported_count} mesures")
        messagebox.showinfo(
            "Export terminé",
            f"Historique exporté du {start_date} au {end_date}.\n"
            f"{exported_count} mesure(s) exportée(s).\n"
            f"Demande SAV jointe : {sav_note.name}\n\n{destination}",
            parent=parent,
        )
    except Exception as e:
        status_text.set_text(f"Export impossible — {e}")
    fig.canvas.draw_idle()

def capture_screen(event=None):
    """Enregistre la page affichée avec un repère de date et de version."""
    captured_at = datetime.now()
    filename = f"hoymiles_capture_{captured_at.strftime('%Y-%m-%d_%H-%M-%S')}.png"
    initial_dir = Path.home() / "Pictures"
    if not initial_dir.exists():
        initial_dir = BASE
    destination = filedialog.asksaveasfilename(
        title="Enregistrer la capture Hoymiles",
        initialdir=str(initial_dir),
        initialfile=filename,
        defaultextension=".png",
        filetypes=[("Image PNG", "*.png")],
        parent=dialog_parent(),
    )
    if not destination:
        return
    stamp = fig.text(
        0.985, 0.008,
        f"Capture : {captured_at.strftime('%d/%m/%Y %H:%M:%S')}  |  Boîte noire Hoymiles v{VERSION}",
        ha="right", va="bottom", fontsize=8.2, color="#0f172a",
        bbox={"boxstyle": "round,pad=0.25", "facecolor": "white", "edgecolor": "#94a3b8", "alpha": 0.88},
        zorder=100,
    )
    try:
        fig.savefig(destination, dpi=160, facecolor=fig.get_facecolor())
        messagebox.showinfo(
            "Capture enregistrée",
            f"Image prête à envoyer à Hoymiles :\n{destination}",
            parent=dialog_parent(),
        )
    except Exception as exc:
        messagebox.showerror("Capture impossible", str(exc), parent=dialog_parent())
    finally:
        stamp.remove()
        fig.canvas.draw_idle()


def hoymiles_cli_path():
    """Retourne le client local Hoymiles, sous Windows comme sous macOS."""
    executable_dir = Path(sys.executable).resolve().parent
    project_venv_dir = Path(__file__).resolve().parent / ".venv" / "bin"
    candidates = (
        project_venv_dir / "hoymiles-wifi",
        executable_dir / "hoymiles-wifi",
        executable_dir / "hoymiles-wifi.exe",
    )
    return next((str(candidate) for candidate in candidates if candidate.exists()), "hoymiles-wifi")


def redact_dtu_secrets(value):
    """Supprime les secrets des réponses DTU avant affichage ou export SAV.

    Le diagnostic reste utile (noms des paramètres et état du DTU), mais ne
    doit jamais divulguer un mot de passe de box, une clé Wi-Fi ou un jeton.
    """
    if isinstance(value, dict):
        safe = {}
        for key, item in value.items():
            safe[key] = "*** MASQUÉ POUR LA CONFIDENTIALITÉ ***" \
                if SENSITIVE_DTU_FIELD.search(str(key)) else redact_dtu_secrets(item)
        return safe
    if isinstance(value, list):
        return [redact_dtu_secrets(item) for item in value]
    return value


def redact_dtu_secrets_from_text(text):
    """Filet de sécurité si le DTU renvoie du texte non JSON."""
    pattern = re.compile(
        r"(?im)(\b(?:pass(?:word|phrase)?|pwd|psk|wifi[_-]?(?:key|password|passphrase)|"
        r"secret|token|api[_-]?key|credential)\b\s*[:=]\s*)([^\r\n,;}]+)"
    )
    return pattern.sub(r"\1*** MASQUÉ POUR LA CONFIDENTIALITÉ ***", text)


def summarize_dtu_links(payload):
    """Résume les liaisons observables sans inventer de qualité de signal."""
    lines = ["", "ÉTAT DES LIAISONS OBSERVABLES"]
    meter_data = payload.get("meterData")
    if isinstance(meter_data, list) and meter_data and isinstance(meter_data[0], dict):
        meter = meter_data[0]
        grid = meter.get("phaseTotalPower", meter.get("phaseAPower"))
        lines.append("DDSU ↔ DTU : réponse compteur reçue")
        if grid is None:
            lines.append("Puissance réseau DDSU : champ absent dans la réponse")
        else:
            lines.append(f"Puissance réseau mesurée par le DDSU : {grid} W")
        lines.append("Qualité DDSU ↔ DTU : le DTU ne publie ni RSSI ni taux d'erreur RS485 ; seule la présence de la réponse est vérifiable.")
    else:
        lines.append("DDSU ↔ DTU : aucune réponse meterData reçue — liaison ou compteur à vérifier.")

    sgs_data = payload.get("sgsData")
    pv_data = payload.get("pvData")
    if isinstance(sgs_data, list) and sgs_data:
        lines.append(f"DTU ↔ micro-onduleurs : réponse passerelle reçue ({len(sgs_data)} groupe(s) de données).")
        warnings = [entry.get("warningNumber") for entry in sgs_data if isinstance(entry, dict) and entry.get("warningNumber") not in (None, 0)]
        if warnings:
            lines.append("Avertissement(s) DTU brut(s) : " + ", ".join(str(value) for value in warnings))
    else:
        lines.append("DTU ↔ micro-onduleurs : aucune donnée passerelle reçue.")

    if isinstance(pv_data, list) and pv_data:
        lines.append(f"Micro-onduleurs / entrées PV répondants : {len(pv_data)}")
        error_codes = []
        for entry in pv_data:
            if not isinstance(entry, dict):
                continue
            code = entry.get("errorCode")
            if code not in (None, 0):
                port = entry.get("portNumber", "?")
                error_codes.append(f"port {port} : code {code}")
        if error_codes:
            lines.append("Codes bruts remontés par les micro-onduleurs : " + " ; ".join(error_codes))
        else:
            lines.append("Codes bruts remontés par les micro-onduleurs : aucun code non nul.")
    else:
        lines.append("Micro-onduleurs / entrées PV : données non publiées par le DTU.")
    lines.append("Qualité DTU ↔ micro-onduleurs : le DTU ne fournit pas de niveau radio exploitable ; ce rapport indique uniquement les réponses, avertissements et codes publiés.")
    return lines


def summarize_local_observations():
    """Ajoute au rapport les seules observations locales vérifiables.

    Cette synthèse n'interprète pas la régulation : elle donne au SAV le
    dernier point connu et la cadence d'acquisition, utiles pour recouper
    une anomalie avec l'historique CSV.
    """
    lines = ["", "SYNTHÈSE DES MESURES LOCALES (lecture de l'application)"]
    if not times:
        return lines + ["Aucune mesure locale enregistrée pendant cette session."]

    index = len(times) - 1
    last_time = times[index]
    pv = ac_power[index] if index < len(ac_power) else float("nan")
    ddsu = grid_power[index] if index < len(grid_power) else float("nan")
    linky = linky_power[index] if index < len(linky_power) else float("nan")
    lines.append(f"Dernière mesure locale : {last_time:%d/%m/%Y %H:%M:%S}")
    lines.append(f"Production PV publiée par le DTU : {pv:.1f} W")
    lines.append(f"Puissance réseau DDSU publiée par le DTU : {ddsu:+.1f} W")
    if linky == linky:  # NaN n'est jamais égal à lui-même.
        lines.append(f"Puissance Linky/Dinky indépendante : {linky:+.1f} W")
        lines.append(f"Écart instantané DDSU ↔ Linky : {ddsu - linky:+.1f} W")
    else:
        lines.append("Puissance Linky/Dinky indépendante : indisponible pour ce point.")

    recent_count = min(len(times), 20)
    recent_times = times[-recent_count:]
    if recent_count >= 2:
        elapsed = (recent_times[-1] - recent_times[0]).total_seconds()
        average_period = elapsed / (recent_count - 1)
        lines.append(
            f"Cadence locale récente : {recent_count} mesures sur {elapsed:.0f} s "
            f"(moyenne {average_period:.1f} s entre deux mesures)."
        )
    lines.append(
        "Note : l'écart DDSU ↔ Linky est un constat de mesure ; il ne permet pas, "
        "à lui seul, d'identifier l'origine du défaut."
    )
    return lines


def collect_dtu_diagnostic():
    """Collecte uniquement des réponses de lecture, sans écrire dans le DTU."""
    startupinfo = None
    creationflags = 0
    if hasattr(subprocess, "STARTUPINFO"):
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    collected_at = datetime.now()
    lines = [
        "RAPPORT DIAGNOSTIC DTU — LECTURE SEULE",
        "À transmettre au SAV Hoymiles avec les captures d'écran et l'historique CSV.",
        SAV_CONFIRMATION_REQUEST,
        "Aucun réglage, aucune limite de puissance et aucun redémarrage ne sont envoyés par cette fonction.",
        "",
        f"Date / heure : {collected_at:%d/%m/%Y %H:%M:%S}",
        f"Version Boîte noire Hoymiles : {VERSION}",
        f"Hôte DTU interrogé : {HOST}",
        f"Dernière réponse DTU : {last_success:%d/%m/%Y %H:%M:%S}" if last_success else "Dernière réponse DTU : aucune pendant cette session",
        f"Échecs de lecture cumulés depuis le lancement : {dtu_failures}",
        "",
        "PARAMÈTRES LOCAUX D'AFFICHAGE (non envoyés au DTU)",
        f"Référence limite Wi-Fi : {CONFIG.get('dtu_wifi_limit_pct', DEFAULT_DTU_LIMIT_PCT)} %",
        f"Référence limite LAN : {CONFIG.get('dtu_lan_limit_pct', DEFAULT_DTU_LIMIT_PCT)} %",
        "",
    ]
    lines.extend(summarize_local_observations())
    if str(HOST) != DEFAULT_DTU_HOST:
        lines.extend(("", "DDSU MODBUS TCP — FC04, lecture seule",
                      json.dumps(read_ddsu_modbus(HOST), ensure_ascii=False, indent=2),
                      "Les valeurs brutes ne sont pas des mesures valides si le compteur est hors ligne.",
                      "Le signe et le facteur de puissance réseau restent à vérifier avant affichage."))
        return "\n".join(lines) + "\n"
    lines.extend(("", "RÉPONSES BRUTES DU DTU"))

    # Ces commandes commencent toutes par « get » : elles lisent les données
    # publiées par le DTU et n'appellent jamais les commandes set/restart.
    commands = (
        "get-real-data-new",
        "get-version-info",
        "get-information-data",
        "get-alarm-list",
        "get-config",
    )
    cli = hoymiles_cli_path()
    for command in commands:
        lines.extend(("", f"--- {command} (lecture seule) ---"))
        cmd = [cli, "--host", HOST, "--as-json", "--disable-interactive", "--timeout", "5", command]
        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True, timeout=8,
                startupinfo=startupinfo, creationflags=creationflags,
            )
            raw = (result.stdout or result.stderr or "Aucune réponse").strip()
            try:
                parsed = json.loads(raw)
                if command == "get-real-data-new" and isinstance(parsed, dict):
                    lines.extend(summarize_dtu_links(parsed))
                lines.append(json.dumps(
                    redact_dtu_secrets(parsed), ensure_ascii=False, indent=2, sort_keys=True
                ))
            except (json.JSONDecodeError, TypeError):
                lines.append(redact_dtu_secrets_from_text(raw))
        except Exception as exc:
            lines.append(f"Erreur de lecture : {exc}")
    return "\n".join(lines) + "\n"


def open_dtu_diagnostic(event=None):
    """Ouvre la page de diagnostic et permet son export pour le SAV Hoymiles."""
    parent = dialog_parent()
    if parent is None:
        messagebox.showwarning("Diagnostic DTU", "La fenêtre de diagnostic n'est pas disponible.")
        return

    dialog = tk.Toplevel(parent)
    dialog.title("Diagnostic DTU — SAV Hoymiles")
    dialog.geometry("820x620")
    dialog.minsize(680, 460)
    dialog.transient(parent)

    header = tk.Label(
        dialog,
        text="Diagnostic DTU — lecture seule\nRapport destiné au SAV Hoymiles : aucune commande de réglage n'est envoyée.",
        justify="left", anchor="w", padx=14, pady=12,
        fg="#0f3b68", font=("Arial", 10, "bold"),
    )
    header.pack(fill="x")
    text_area = tk.Text(dialog, wrap="word", font=("Consolas", 9), padx=12, pady=10)
    text_area.pack(fill="both", expand=True, padx=14, pady=(0, 10))
    footer = tk.Frame(dialog)
    footer.pack(fill="x", padx=14, pady=(0, 14))
    report = {"text": ""}

    def refresh():
        text_area.config(state="normal")
        text_area.delete("1.0", "end")
        text_area.insert("end", "Lecture des informations DTU en cours…\n")
        text_area.config(state="disabled")
        dialog.update_idletasks()
        report["text"] = collect_dtu_diagnostic()
        text_area.config(state="normal")
        text_area.delete("1.0", "end")
        text_area.insert("end", report["text"])
        text_area.config(state="disabled")

    def save_report():
        if not report["text"]:
            return
        filename = f"diagnostic_dtu_sav_hoymiles_{datetime.now():%Y-%m-%d_%H-%M-%S}.txt"
        destination = filedialog.asksaveasfilename(
            title="Enregistrer le rapport diagnostic pour le SAV Hoymiles",
            initialdir=str(Path.home() / "Desktop"), initialfile=filename,
            defaultextension=".txt", filetypes=[("Rapport texte", "*.txt")], parent=dialog,
        )
        if not destination:
            return
        Path(destination).write_text(report["text"], encoding="utf-8")
        messagebox.showinfo(
            "Rapport enregistré",
            f"Rapport prêt à joindre au SAV Hoymiles :\n{destination}", parent=dialog,
        )

    tk.Button(footer, text="Actualiser (lecture seule)", width=25, command=refresh).pack(side="left")
    tk.Button(footer, text="Enregistrer rapport SAV", width=25, command=save_report).pack(side="left", padx=8)
    tk.Button(footer, text="Fermer", width=12, command=dialog.destroy).pack(side="right")
    refresh()

showing_bilan = False
showing_comparison = False
bilan_period = "24h"
edf_cost_details = {"message": "Aucun bilan EDF n'est encore disponible."}
comparison_details = {"message": "Aucune comparaison n'est encore disponible."}
# Le haut du graphique est volontairement abaissé : la légende dispose ainsi
# d'une bande dédiée entre le tracé et les boutons EDF, sans chevauchement.
bilan_source_text = fig.text(0.08, 0.245, "", fontsize=8, color="#334155", visible=False)

bilan_ax = fig.add_axes([0.08, 0.34, 0.83, 0.40])
bilan_ax.set_visible(False)
bilan_cost_ax = bilan_ax.twinx()
bilan_cost_ax.set_visible(False)
comparison_ax = fig.add_axes([0.08, 0.34, 0.83, 0.40])
comparison_ax.set_visible(False)

def float_from_user(value, label):
    try:
        return float(value.replace(",", ".").strip())
    except Exception:
        raise ValueError(f"Valeur invalide pour {label}")

def parse_hc_ranges(value):
    ranges = []
    for part in str(value or "").split(","):
        if "-" not in part:
            continue
        start, end = (text.strip() for text in part.split("-", 1))
        try:
            sh, sm = (int(x) for x in start.split(":"))
            eh, em = (int(x) for x in end.split(":"))
            ranges.append((sh * 60 + sm, eh * 60 + em))
        except Exception:
            pass
    return ranges

def is_hc(when, ranges):
    minute = when.hour * 60 + when.minute
    for start, end in ranges:
        if start <= end and start <= minute < end:
            return True
        if start > end and (minute >= start or minute < end):
            return True
    return False

def calculate_dinky_energy(start, end):
    """Déduit les kWh importés de l'écart entre deux index Linky HC/HP."""
    samples = list(zip(linky_hc_index, linky_hp_index))
    samples = [(when_hc, hc, hp) for ((when_hc, hc), (when_hp, hp)) in samples
               if when_hc == when_hp and when_hc <= end]
    if len(samples) < 2:
        return None
    before = [sample for sample in samples if sample[0] <= start]
    first = before[-1] if before else samples[0]
    last = samples[-1]
    if last[0] <= first[0]:
        return None
    hc = last[1] - first[1]
    hp = last[2] - first[2]
    if hc < -0.01 or hp < -0.01:
        return None
    return {
        "hc": max(0.0, hc),
        "hp": max(0.0, hp),
        "total": max(0.0, hc) + max(0.0, hp),
        "complete": bool(before) and first[0] <= start + timedelta(minutes=2),
        "from": first[0],
    }

def dinky_energy_for_period(start, end):
    """Le bilan reste disponible même si le journal d'index est incomplet.

    Les index du Dinky sont un complément au calcul DDSU : une ligne CSV
    abîmée ou une lecture simultanée ne doit donc jamais empêcher
    l'ouverture de la page Bilan.
    """
    try:
        return calculate_dinky_energy(start, end)
    except Exception:
        return None

def calculate_bilan_day():
    tariffs = CONFIG["tarifs_edf"]
    ranges = parse_hc_ranges(tariffs.get("plages_hc", ""))
    direction = 1 if tariffs.get("ddsu_import_positif", True) else -1
    today = datetime.now().date()
    now = datetime.now()
    start = datetime.combine(today, datetime.min.time())
    result = {"pv": 0.0, "auto": 0.0, "edf": 0.0, "hp": 0.0, "hc": 0.0, "cost": 0.0}

    for index, when in enumerate(times):
        if when.date() != today:
            continue
        next_when = times[index + 1] if index + 1 < len(times) else now
        seconds = min((next_when - when).total_seconds(), 180)
        if seconds <= 0:
            continue
        pv = max(0.0, float(ac_power[index]))
        grid = direction * float(grid_power[index])
        edf = max(0.0, grid)
        home = max(0.0, pv + grid)
        auto = min(pv, home)
        factor = seconds / 3_600_000
        result["pv"] += pv * factor
        result["auto"] += auto * factor
        result["edf"] += edf * factor
        if is_hc(when, ranges):
            result["hc"] += edf * factor
        else:
            result["hp"] += edf * factor

    hp_price = float(tariffs.get("hp_eur_kwh", 0.0) or 0.0)
    hc_price = float(tariffs.get("hc_eur_kwh", 0.0) or 0.0)
    daily = float(tariffs.get("abonnement_journalier_eur", tariffs.get("abonnement_mensuel_eur", 0.0)) or 0.0)
    result["cost"] = result["hp"] * hp_price + result["hc"] * hc_price + daily
    result["dinky"] = dinky_energy_for_period(start, now)
    return result

def calculate_bilan_period():
    """Calcule le bilan pour la période sélectionnée, sans calculer d'injection."""
    tariffs = CONFIG["tarifs_edf"]
    direction = 1 if tariffs.get("ddsu_import_positif", True) else -1
    now = datetime.now()
    titles = {
        "suivi": "Bilan consommation — suivi instantané",
        "jour": "Bilan consommation — aujourd'hui",
        "semaine": "Bilan consommation — cette semaine",
        "mois": "Bilan consommation — ce mois",
        "annee": "Bilan consommation — cette année",
    }
    if bilan_period == "jour":
        result = calculate_bilan_day()
        result.update({"instant": False, "title": titles["jour"]})
        return result
    if bilan_period == "suivi":
        result = {"pv": 0.0, "auto": 0.0, "edf": 0.0, "hp": 0.0, "hc": 0.0, "cost": 0.0,
                  "instant": True, "title": titles["suivi"], "dinky": None}
        if times:
            pv = max(0.0, float(ac_power[-1]))
            grid = direction * float(grid_power[-1])
            result.update({"pv": pv, "auto": min(pv, max(0.0, pv + grid)), "edf": max(0.0, grid)})
        return result

    if bilan_period == "semaine":
        start = datetime.combine(now.date() - timedelta(days=now.weekday()), datetime.min.time())
    elif bilan_period == "mois":
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    else:
        start = now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)

    ranges = parse_hc_ranges(tariffs.get("plages_hc", ""))
    result = {"pv": 0.0, "auto": 0.0, "edf": 0.0, "hp": 0.0, "hc": 0.0, "cost": 0.0,
              "instant": False, "title": titles[bilan_period]}
    for index, when in enumerate(times):
        if when < start or when > now:
            continue
        next_when = times[index + 1] if index + 1 < len(times) else now
        seconds = min((next_when - when).total_seconds(), 180)
        if seconds <= 0:
            continue
        pv = max(0.0, float(ac_power[index]))
        grid = direction * float(grid_power[index])
        edf = max(0.0, grid)
        factor = seconds / 3_600_000
        result["pv"] += pv * factor
        result["auto"] += min(pv, max(0.0, pv + grid)) * factor
        result["edf"] += edf * factor
        result["hc" if is_hc(when, ranges) else "hp"] += edf * factor

    hp_price = float(tariffs.get("hp_eur_kwh", 0.0) or 0.0)
    hc_price = float(tariffs.get("hc_eur_kwh", 0.0) or 0.0)
    daily = float(tariffs.get("abonnement_journalier_eur", tariffs.get("abonnement_mensuel_eur", 0.0)) or 0.0)
    subscription = 0.0
    day = start.date()
    while day <= now.date():
        subscription += daily
        day += timedelta(days=1)
    result["cost"] = result["hp"] * hp_price + result["hc"] * hc_price + subscription
    result["dinky"] = dinky_energy_for_period(start, now)
    return result

FRENCH_WEEKDAYS = ("Lun", "Mar", "Mer", "Jeu", "Ven", "Sam", "Dim")


def rolling_week_window(now):
    """Les sept derniers jours, y compris aujourd'hui, dans l'ordre réel."""
    start = datetime.combine(now.date() - timedelta(days=6), datetime.min.time())
    labels = [
        f"{FRENCH_WEEKDAYS[(start.date() + timedelta(days=offset)).weekday()]} "
        f"{(start.date() + timedelta(days=offset)).day}"
        for offset in range(7)
    ]
    return start, labels


def automatic_energy_series(period, now):
    """Produit les kWh PV et EDF par créneau à partir des mesures enregistrées."""
    if period == "24h":
        start = datetime.combine(now.date(), datetime.min.time())
        labels = [f"{hour:02d} h" for hour in range(24)]
        index_for = lambda when: when.hour
        title = "Bilan automatique — dernières 24 h"
    elif period == "semaine":
        start, labels = rolling_week_window(now)
        index_for = lambda when: (when.date() - start.date()).days
        title = "Bilan automatique — 7 derniers jours"
    elif period == "mois":
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        labels = [str(day) for day in range(1, calendar.monthrange(now.year, now.month)[1] + 1)]
        index_for = lambda when: when.day - 1
        title = "Bilan automatique — mois en cours"
    else:
        start = now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
        labels = ["Jan", "Fév", "Mar", "Avr", "Mai", "Juin", "Juil", "Août", "Sep", "Oct", "Nov", "Déc"]
        index_for = lambda when: when.month - 1
        title = "Bilan automatique — année en cours"

    production = [0.0] * len(labels)
    for index, when in enumerate(times):
        if when < start or when > now:
            continue
        next_when = times[index + 1] if index + 1 < len(times) else now
        seconds = min((next_when - when).total_seconds(), 180)
        if seconds <= 0:
            continue
        try:
            bucket = index_for(when)
            if not 0 <= bucket < len(labels):
                continue
            factor = seconds / 3_600_000
            production[bucket] += max(0.0, float(ac_power[index])) * factor
        except (IndexError, TypeError, ValueError):
            continue

    if not equipment_enabled("linky"):
        hc, hp = [0.0] * len(labels), [0.0] * len(labels)
        ranges = parse_hc_ranges(CONFIG["tarifs_edf"].get("plages_hc", ""))
        samples_used = 0
        if equipment_enabled("shelly"):
            direction = -1 if CONFIG["shelly"].get("grid_export_positive", False) else 1
            for index, when in enumerate(times):
                if not start <= when <= now:
                    continue
                value = finite_mobile_value(shelly_b_power[index])
                if value is None:
                    continue
                next_when = times[index + 1] if index + 1 < len(times) else now
                seconds = max(0, min((next_when - when).total_seconds(), 180))
                bucket = index_for(when)
                if not 0 <= bucket < len(labels) or not seconds:
                    continue
                samples_used += 1
                target = hc if is_hc(when, ranges) else hp
                target[bucket] += max(0.0, direction * value) * seconds / 3_600_000
        source = ("Estimation Shelly sur les mesures enregistrées ; HC/HP selon les plages configurées"
                  if samples_used else "Achat réseau indisponible : aucune mesure pour cette période")
        return labels, production, [a + b for a, b in zip(hc, hp)], hc, hp, title, source, start

    # Achat EDF : seule la Téléinfo du Linky (Dinky 4) fait foi, jamais le DDSU.
    # Le bilan repose sur les variations des index cumulés enregistrés.
    index_hc, index_hp = [0.0] * len(labels), [0.0] * len(labels)
    index_samples = list(zip(linky_hc_index, linky_hp_index))
    index_samples = [(when_hc, value_hc, value_hp) for ((when_hc, value_hc), (when_hp, value_hp)) in index_samples
                     if when_hc == when_hp]
    for previous, current in zip(index_samples, index_samples[1:]):
        _, previous_hc, previous_hp = previous
        current_when, current_hc, current_hp = current
        if current_when < start or current_when > now:
            continue
        try:
            bucket = index_for(current_when)
            if not 0 <= bucket < len(labels):
                continue
            index_hc[bucket] += max(0.0, float(current_hc) - float(previous_hc))
            index_hp[bucket] += max(0.0, float(current_hp) - float(previous_hp))
        except (IndexError, TypeError, ValueError):
            continue

    # Les index cumulés sont la référence de facturation. Les barres SVG
    # du Dinky ne garantissent pas la même période et ne doivent jamais
    # remplacer ces relevés, même lorsqu'ils indiquent zéro achat.
    hc, hp = index_hc, index_hp
    source = "Index Linky HC/HP enregistrés — périodes couvertes uniquement"
    achat_edf = [hc_value + hp_value for hc_value, hp_value in zip(hc, hp)]
    return labels, production, achat_edf, hc, hp, title, source, start

def hoymiles_ddsu_energy_series(period, now):
    """Énergie estimée uniquement avec les données locales DTU + DDSU.

    Cette série n'appelle jamais le Dinky et ne contient donc aucune mesure
    Linky. Le signe du DDSU utilise le réglage déjà présent dans Tarifs EDF.
    """
    if period == "24h":
        start = datetime.combine(now.date(), datetime.min.time())
        labels = [f"{hour:02d} h" for hour in range(24)]
        index_for = lambda when: when.hour
    elif period == "semaine":
        start, labels = rolling_week_window(now)
        index_for = lambda when: (when.date() - start.date()).days
    elif period == "mois":
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        labels = [str(day) for day in range(1, calendar.monthrange(now.year, now.month)[1] + 1)]
        index_for = lambda when: when.day - 1
    else:
        start = now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
        labels = ["Jan", "Fév", "Mar", "Avr", "Mai", "Juin", "Juil", "Août", "Sep", "Oct", "Nov", "Déc"]
        index_for = lambda when: when.month - 1

    production = [0.0] * len(labels)
    ddsu_import = [0.0] * len(labels)
    ddsu_hc = [0.0] * len(labels)
    ddsu_hp = [0.0] * len(labels)
    direction = 1 if CONFIG["tarifs_edf"].get("ddsu_import_positif", True) else -1
    ranges = parse_hc_ranges(CONFIG["tarifs_edf"].get("plages_hc", ""))
    for index, when in enumerate(times):
        if when < start or when > now:
            continue
        next_when = times[index + 1] if index + 1 < len(times) else now
        seconds = min((next_when - when).total_seconds(), 180)
        if seconds <= 0:
            continue
        try:
            bucket = index_for(when)
            if not 0 <= bucket < len(labels):
                continue
            factor = seconds / 3_600_000
            production[bucket] += max(0.0, float(ac_power[index])) * factor
            imported = max(0.0, direction * float(grid_power[index])) * factor
            ddsu_import[bucket] += imported
            if is_hc(when, ranges):
                ddsu_hc[bucket] += imported
            else:
                ddsu_hp[bucket] += imported
        except (IndexError, TypeError, ValueError):
            continue
    return labels, production, ddsu_import, ddsu_hc, ddsu_hp, start

def subscription_series(period, start, now, count, daily_subscription):
    """Répartit l'abonnement dans les colonnes de coût, sans le mélanger aux kWh."""
    values = [0.0] * count
    if daily_subscription <= 0:
        return values
    if period == "24h":
        return [daily_subscription / count] * count
    day = start.date()
    while day <= now.date():
        if period == "semaine":
            index = (day - start.date()).days
        elif period == "mois":
            index = day.day - 1
        else:
            index = day.month - 1
        if 0 <= index < count:
            values[index] += daily_subscription
        day += timedelta(days=1)
    return values

def automatic_month_subscription(now, daily_subscription):
    """Calcule l'abonnement écoulé depuis le 1er, sans le figer dans un relevé."""
    if daily_subscription <= 0:
        return 0.0
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    # EDF met habituellement à jour ses données avec les journées terminées.
    completed_days = max(0, (now.date() - month_start.date()).days)
    return completed_days * daily_subscription

def latest_dinky_indexes():
    """Retourne le dernier index connu, sans imposer une nouvelle lecture réseau."""
    if equipment_enabled("linky") and linky_hc_index and linky_hp_index:
        return {"hc": float(linky_hc_index[-1][1]), "hp": float(linky_hp_index[-1][1])}
    return None

def real_edf_month_totals(now):
    """Total EDF vérifié, complété uniquement par les index après la saisie.

    Le relevé EDF couvre déjà tout ce qui précède sa date de saisie. Les kWh
    enregistrés auparavant par le logiciel ne sont donc jamais ajoutés une
    seconde fois. Après le relevé, les nouveaux index Dinky prolongent le total.
    """
    month = now.strftime("%Y-%m")
    reading = CONFIG.get("releves_edf", {}).get(month, {})
    try:
        hc = max(0.0, float(reading["hc_kwh"]))
        hp = max(0.0, float(reading["hp_kwh"]))
        saved_subscription = max(0.0, float(reading["abonnement_eur"]))
    except (KeyError, TypeError, ValueError):
        return None

    tariffs = CONFIG.get("tarifs_edf", {})
    try:
        daily_subscription = max(0.0, float(tariffs.get("abonnement_journalier_eur", 0.0) or 0.0))
    except (TypeError, ValueError):
        daily_subscription = 0.0
    # Dès qu'un tarif journalier est renseigné, l'abonnement évolue tout seul.
    # L'ancienne valeur manuelle reste un secours pour les anciens relevés.
    subscription = automatic_month_subscription(now, daily_subscription) if daily_subscription > 0 else saved_subscription

    current = latest_dinky_indexes()
    try:
        base_hc = float(reading["dinky_hc_index"])
        base_hp = float(reading["dinky_hp_index"])
        if current is not None:
            hc += max(0.0, current["hc"] - base_hc)
            hp += max(0.0, current["hp"] - base_hp)
    except (KeyError, TypeError, ValueError):
        pass
    return hc, hp, subscription, reading.get("saisi_le", "")

def replace_total(values, total, fallback_index):
    """Conserve la forme des barres lorsque possible, mais rend le total exact."""
    previous = sum(values)
    if previous > 0:
        factor = total / previous
        return [value * factor for value in values]
    result = [0.0] * len(values)
    if result:
        result[max(0, min(fallback_index, len(result) - 1))] = total
    return result

def draw_bilan():
    if not showing_bilan:
        return
    now = datetime.now()
    labels, production, achat_edf, hc, hp, title, dinky_source, start = automatic_energy_series(bilan_period, now)
    bilan_source_text.set_text(dinky_source)
    tariffs = CONFIG["tarifs_edf"]
    hp_price = float(tariffs.get("hp_eur_kwh", 0.0) or 0.0)
    hc_price = float(tariffs.get("hc_eur_kwh", 0.0) or 0.0)
    daily_subscription = float(tariffs.get("abonnement_journalier_eur", tariffs.get("abonnement_mensuel_eur", 0.0)) or 0.0)
    real_reading = real_edf_month_totals(now)
    real_note = ""
    if real_reading is not None and bilan_period in ("mois", "annee"):
        real_hc, real_hp, real_subscription, entered_at = real_reading
        current_bucket = now.day - 1 if bilan_period == "mois" else now.month - 1
        if bilan_period == "annee":
            # Dans l'année, seule la colonne du mois en cours est remplacée.
            hc[current_bucket] = real_hc
            hp[current_bucket] = real_hp
        # Dans le mois, un relevé EDF est un total cumulatif. Il ne doit pas
        # être placé artificiellement dans la barre du jour de saisie.
        # Les barres journalières restent donc les seules mesures détaillées
        # réellement reçues du Dinky depuis le démarrage du logiciel.
        achat_edf = [hc_value + hp_value for hc_value, hp_value in zip(hc, hp)]
        real_note = f" — relevé EDF réel {entered_at}" if entered_at else " — relevé EDF réel"
    hp_cost = [value * hp_price for value in hp]
    hc_cost = [value * hc_price for value in hc]
    subscription = subscription_series(bilan_period, start, now, len(labels), daily_subscription)
    if real_reading is not None and bilan_period in ("mois", "annee"):
        if bilan_period == "mois":
            subscription = replace_total(subscription, real_reading[2], now.day - 1)
        else:
            subscription[now.month - 1] = real_reading[2]
    bilan_ax.clear()
    bilan_cost_ax.clear()
    bilan_cost_ax.set_visible(True)
    bilan_ax.set_facecolor((1, 1, 1, 0.48))
    bilan_cost_ax.set_facecolor((1, 1, 1, 0.0))
    positions = list(range(len(labels)))
    pv_positions = [position - 0.20 for position in positions]
    edf_positions = [position + 0.20 for position in positions]
    edf_bar_width = 0.38
    bilan_ax.bar(pv_positions, production, width=edf_bar_width, color=PV_COLOR, label="Production PV")
    bilan_cost_ax.bar(
        edf_positions, subscription, width=edf_bar_width, align="center",
        facecolor="#eff6ff", edgecolor="#1d4ed8", linewidth=1.10, label="Abonnement EDF",
    )
    bilan_cost_ax.bar(
        edf_positions, hp_cost, width=edf_bar_width, align="center", bottom=subscription,
        facecolor="#1d4ed8", edgecolor="#1d4ed8", linewidth=1.10, label=("Achat Linky/Dinky HP" if equipment_enabled("linky") else "Estimation Shelly HP" if equipment_enabled("shelly") else "Achat HP indisponible"),
    )
    hp_and_subscription = [fixed + hp_value for fixed, hp_value in zip(subscription, hp_cost)]
    bilan_cost_ax.bar(
        edf_positions, hc_cost, width=edf_bar_width, align="center", bottom=hp_and_subscription,
        facecolor="#ffffff", edgecolor="#1d4ed8", linewidth=1.10, hatch="///",
        label=("Achat Linky/Dinky HC" if equipment_enabled("linky") else "Estimation Shelly HC" if equipment_enabled("shelly") else "Achat HC indisponible"),
    )
    # Un seul contour extérieur, ajouté après les trois segments : les bords
    # Abonnement / HP / HC restent ainsi strictement sur le même alignement.
    edf_total_cost = [fixed + hp_value + hc_value for fixed, hp_value, hc_value in zip(subscription, hp_cost, hc_cost)]
    bilan_cost_ax.bar(
        edf_positions, edf_total_cost, width=edf_bar_width, align="center",
        facecolor="none", edgecolor="#1d4ed8", linewidth=1.10, label="_nolegend_",
    )
    bilan_ax.set_xticks(positions)
    bilan_ax.set_xticklabels(labels, rotation=0 if len(labels) <= 12 else 60, ha="right" if len(labels) > 12 else "center")
    bilan_ax.set_ylabel("Énergie (kWh)")
    bilan_ax.grid(axis="y", color="#cbd5e1", linewidth=0.45)
    bilan_ax.set_axisbelow(True)
    bilan_ax.spines["top"].set_visible(False)
    bilan_ax.spines["right"].set_visible(False)
    bilan_cost_ax.set_ylabel("Coût EDF (€)", color="#334155")
    # Axe dédié aux euros : il reste toujours à droite, même après un
    # changement de période ou un rafraîchissement du bilan.
    bilan_cost_ax.yaxis.set_label_position("right")
    bilan_cost_ax.yaxis.tick_right()
    bilan_cost_ax.tick_params(axis="y", colors="#334155")
    bilan_cost_ax.spines["top"].set_visible(False)
    bilan_cost_ax.spines["left"].set_visible(False)
    bilan_cost_ax.spines["right"].set_visible(True)
    left_handles, left_labels = bilan_ax.get_legend_handles_labels()
    right_handles, right_labels = bilan_cost_ax.get_legend_handles_labels()
    bilan_ax.legend(
        left_handles + right_handles, left_labels + right_labels,
        loc="lower left", bbox_to_anchor=(0.0, 1.01), frameon=False, ncol=2,
        borderaxespad=0.0, fontsize=9,
    )
    # Le titre reste au-dessus de la ligne des boutons ; la légende occupe
    # seule la bande située juste au-dessus du graphique.
    bilan_ax.set_title(f"{title} — v{VERSION}", loc="left", fontsize=14, pad=82)
    total_pv = sum(production)
    chart_hc_total = sum(hc)
    chart_hp_total = sum(hp)
    displayed_hc_total = real_reading[0] if real_reading is not None and bilan_period in ("mois", "annee") else chart_hc_total
    displayed_hp_total = real_reading[1] if real_reading is not None and bilan_period in ("mois", "annee") else chart_hp_total
    displayed_hc_cost = displayed_hc_total * hc_price
    displayed_hp_cost = displayed_hp_total * hp_price
    total_edf = chart_hc_total + chart_hp_total
    subscription_cost = sum(subscription)
    estimated_cost = sum(hp_cost) + sum(hc_cost) + subscription_cost
    if real_reading is not None and bilan_period in ("mois", "annee"):
        # Le relevé manuel est la référence pour les totaux et le coût affichés.
        total_edf = real_reading[0] + real_reading[1]
        subscription_cost = real_reading[2]
        estimated_cost = real_reading[0] * hc_price + real_reading[1] * hp_price + subscription_cost
    tariff_note = "Tarifs à renseigner" if not (tariffs.get("hp_eur_kwh") or tariffs.get("hc_eur_kwh")) else \
        f"HP {hp_price:.4f} €/kWh  |  HC {hc_price:.4f} €/kWh  |  Abo {daily_subscription:.2f} €/jour"
    manual_reading = CONFIG.get("releves_edf", {}).get(now.strftime("%Y-%m"), {})
    manual_details = ""
    try:
        manual_hc = real_reading[0] if real_reading is not None else float(manual_reading["hc_kwh"])
        manual_hp = real_reading[1] if real_reading is not None else float(manual_reading["hp_kwh"])
        manual_subscription = real_reading[2] if real_reading is not None else float(manual_reading["abonnement_eur"])
        manual_energy_cost = manual_hc * hc_price + manual_hp * hp_price
        manual_final_cost = manual_energy_cost + manual_subscription
        manual_details = (
            f"\n\nRelevé EDF manuel — {now:%m/%Y}\n"
            f"• HC : {manual_hc:.2f} kWh\n"
            f"• HP : {manual_hp:.2f} kWh\n"
            f"• Coût énergie HC + HP : {manual_energy_cost:.2f} €\n"
            f"• Abonnement : {manual_subscription:.2f} €\n\n"
            f"TOTAL EDF réel depuis le 1er (abonnement inclus) : {manual_final_cost:.2f} €\n"
            "Ce relevé est utilisé pour le bilan Mois et Année."
        )
    except (KeyError, TypeError, ValueError):
        manual_details = "\n\nAucun relevé EDF manuel enregistré pour ce mois."
    edf_cost_details["message"] = (
        f"{title}\n\n"
        f"Achat réseau : {total_edf:.2f} kWh\n"
        f"• Heures creuses : {displayed_hc_total:.2f} kWh  →  {displayed_hc_cost:.2f} €\n"
        f"• Heures pleines : {displayed_hp_total:.2f} kWh  →  {displayed_hp_cost:.2f} €\n"
        f"• Abonnement : {subscription_cost:.2f} €\n\n"
        f"Coût EDF : {estimated_cost:.2f} €\n\n"
        f"Source : {dinky_source}{real_note}\n{tariff_note}{manual_details}"
    )
    bilan_cursor_data.update({
        "labels": labels,
        "production": production,
        "hc": hc,
        "hp": hp,
        "subscription": subscription,
        "source": dinky_source,
    })

def move_bilan_cursor(x, y):
    global last_bilan_cursor_key
    """Affiche les valeurs réelles d'une colonne du bilan au survol."""
    if not showing_bilan or showing_comparison or x is None or y is None or not bilan_ax.bbox.contains(x, y):
        if bilan_cursor_box.get_visible():
            bilan_cursor_box.set_visible(False)
            last_bilan_cursor_key = None
            fig.canvas.draw_idle()
        return
    labels = bilan_cursor_data["labels"]
    if not labels:
        return
    xdata = bilan_ax.transData.inverted().transform((x, y))[0]
    index = int(round(xdata))
    if not 0 <= index < len(labels):
        if bilan_cursor_box.get_visible():
            bilan_cursor_box.set_visible(False)
            last_bilan_cursor_key = None
            fig.canvas.draw_idle()
        return
    cursor_key = ("bilan", index)
    if last_bilan_cursor_key == cursor_key and bilan_cursor_box.get_visible():
        return
    xfig, _ = fig.transFigure.inverted().transform((x, y))
    if xfig > 0.65:
        bilan_cursor_box.set_ha("right")
        bilan_cursor_box.set_position((xfig - 0.012, 0.785))
    else:
        bilan_cursor_box.set_ha("left")
        bilan_cursor_box.set_position((xfig + 0.012, 0.785))
    bilan_cursor_box.set_text(
        f"{labels[index]}\n"
        f"Production PV  {bilan_cursor_data['production'][index]:.2f} kWh\n"
        f"Achat HC    {bilan_cursor_data['hc'][index]:.2f} kWh\n"
        f"Achat HP    {bilan_cursor_data['hp'][index]:.2f} kWh\n"
        f"Abonnement  {bilan_cursor_data['subscription'][index]:.2f} €\n"
        f"{bilan_cursor_data.get('source', '')}"
    )
    bilan_cursor_box.set_visible(True)
    last_bilan_cursor_key = cursor_key
    fig.canvas.draw_idle()

def show_real_edf_cost(event=None):
    """Affiche le détail du coût sans surcharger la zone du graphique."""
    messagebox.showinfo("Coût EDF réel", edf_cost_details["message"], parent=dialog_parent())


def show_daily_pv_and_consumption_average(event=None):
    """Affiche les moyennes journalières PV et de consommation Linky réelle.

    La consommation provient exclusivement du Dinky/Linky (HP + HC), jamais
    du DDSU. Un relevé EDF manuel remplace le total du mois lorsqu'il existe.
    """
    now = datetime.now()
    _, production, _, hc, hp, title, source, start = automatic_energy_series(bilan_period, now)
    real_reading = real_edf_month_totals(now)

    # Même règle que le graphique bilan : le relevé EDF déclaré est la
    # référence pour le mois courant, et pour sa colonne dans l'année.
    if real_reading is not None and bilan_period in ("mois", "annee"):
        real_hc, real_hp, _, entered_at = real_reading
        bucket = now.day - 1 if bilan_period == "mois" else now.month - 1
        if 0 <= bucket < len(hc):
            hc[bucket] = real_hc
            hp[bucket] = real_hp
        source = f"Relevé EDF manuel ({entered_at})"

    measured_days = {when.date() for when in times if start <= when <= now}
    count = len(measured_days)
    total_pv = sum(production)
    total_hc = sum(hc)
    total_hp = sum(hp)
    total_consumption = total_hc + total_hp

    if count:
        details = (
            f"{title}\n\n"
            f"Jours avec mesures PV : {count}\n\n"
            f"Production PV cumulée : {total_pv:.2f} kWh\n"
            f"Moyenne PV : {total_pv / count:.2f} kWh / jour\n\n"
            f"Achat réseau : {total_consumption:.2f} kWh\n"
            f"• Heures pleines : {total_hp:.2f} kWh\n"
            f"• Heures creuses : {total_hc:.2f} kWh\n"
            f"Moyenne achat réseau : {total_consumption / count:.2f} kWh / jour\n\n"
            f"Source consommation : {source}\n"
            "La consommation ne contient jamais les données DDSU."
        )
    else:
        details = (
            f"{title}\n\n"
            "Aucune mesure PV locale n'est encore disponible pour calculer une moyenne fiable."
        )
    messagebox.showinfo("Moyenne PV et achat réseau / jour", details, parent=dialog_parent())


def calculate_daily_shelly_surplus():
    """Intègre l'injection mesurée par la pince Shelly B, jour par jour.

    Les valeurs sont échantillonnées toutes les minutes. Chaque segment est
    plafonné à trois minutes, afin qu'une coupure du programme n'invente pas
    de l'énergie. Le résultat est une énergie exportée mesurée : une batterie
    ne pourra en récupérer qu'une partie selon sa capacité et son rendement.
    """
    direction = 1 if CONFIG.get("shelly", {}).get("grid_export_positive", False) else -1
    now = datetime.now()
    daily = {}
    coverage_s = {}
    for index, when in enumerate(times):
        if index >= len(shelly_b_power):
            break
        try:
            power = float(shelly_b_power[index])
        except (TypeError, ValueError):
            continue
        if power != power:
            continue
        next_when = times[index + 1] if index + 1 < len(times) else now
        seconds = min((next_when - when).total_seconds(), 180)
        if seconds <= 0:
            continue
        injected_w = max(0.0, direction * power)
        day = when.date()
        daily[day] = daily.get(day, 0.0) + injected_w * seconds / 3_600_000
        coverage_s[day] = coverage_s.get(day, 0.0) + seconds
    return daily, coverage_s


def export_injection_evidence():
    """Exporte le journal brut et un résumé lisible destiné au SAV Hoymiles."""
    if not SHELLY_INJECTION_FILE.exists() or SHELLY_INJECTION_FILE.stat().st_size == 0:
        raise RuntimeError("aucun historique d'injection Shelly disponible")
    target = filedialog.asksaveasfilename(
        title="Exporter les preuves d'injection Hoymiles",
        defaultextension=".csv",
        initialfile=f"preuves_injection_hoymiles_{datetime.now():%Y%m%d_%H%M}.csv",
        filetypes=[("Fichier CSV", "*.csv")],
        parent=dialog_parent(),
    )
    if not target:
        return None
    target_path = Path(target)
    shutil.copyfile(SHELLY_INJECTION_FILE, target_path)

    with SHELLY_INJECTION_FILE.open("r", newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    injection_rows = [row for row in rows if float(row.get("injection_w", 0) or 0) > 0]
    maximum_w = max((float(row.get("injection_w", 0) or 0) for row in rows), default=0.0)
    total_kwh = float(rows[-1].get("cumul_injecte_kwh", 0) or 0) if rows else 0.0
    first_at = rows[0].get("date_heure", "—") if rows else "—"
    last_at = rows[-1].get("date_heure", "—") if rows else "—"
    alert_starts = 0
    previous_alert = False
    for row in rows:
        active = str(row.get("alerte_active", "")).lower() == "oui"
        if active and not previous_alert:
            alert_starts += 1
        previous_alert = active

    summary_path = target_path.with_name(target_path.stem + "_resume.txt")
    summary_path.write_text(
        "PREUVES D'INJECTION RÉSEAU — BOÎTE NOIRE HOYMILES\n"
        f"Version du logiciel : {VERSION}\n"
        f"Période enregistrée : {first_at} au {last_at}\n"
        f"Nombre total de mesures : {len(rows)}\n"
        f"Mesures avec injection : {len(injection_rows)}\n"
        f"Puissance maximale injectée : {maximum_w:.1f} W\n"
        f"Énergie injectée cumulée : {total_kwh:.6f} kWh\n"
        f"Épisodes ayant déclenché une alerte : {alert_starts}\n\n"
        "Source : pince réseau Shelly Pro EM indépendante du DDSU666 et de S-Miles Cloud.\n"
        "Convention : injection_w > 0 signifie une énergie envoyée vers le réseau EDF.\n"
        "Chaque intervalle est plafonné à 180 secondes afin de ne pas inventer d'énergie pendant une coupure.\n",
        encoding="utf-8",
    )
    return target_path, summary_path


def show_daily_shelly_surplus(event=None):
    """Présente le surplus journalier pour estimer l'intérêt d'une batterie."""
    daily, coverage_s = calculate_daily_shelly_surplus()
    if not daily:
        messagebox.showinfo(
            "Surplus solaire / jour",
            "Aucune mesure Shelly B n'est encore disponible.\n\n"
            "Le calcul commencera après les premiers relevés de la pince réseau Shelly.",
            parent=dialog_parent(),
        )
        return
    days = sorted(daily)[-31:]
    total = sum(daily[day] for day in days)
    lines = []
    for day in days:
        minutes = coverage_s.get(day, 0.0) / 60
        lines.append(f"• {day:%d/%m/%Y} : {daily[day]:.2f} kWh injectés  ({minutes:.0f} min mesurées)")
    average = total / len(days)
    details = (
        "Surplus solaire mesuré — pince réseau Shelly\n\n"
        + "\n".join(lines)
        + f"\n\nTotal sur {len(days)} jour(s) mesuré(s) : {total:.2f} kWh"
        + f"\nMoyenne d'injection : {average:.2f} kWh / jour"
        + "\n\nPotentiel batterie : ces kWh sont l'énergie envoyée au réseau. "
          "Une batterie ne récupérera qu'une partie de ce total selon sa capacité, "
          "sa puissance de charge et ses pertes."
    )
    parent = dialog_parent()
    messagebox.showinfo("Surplus solaire / jour", details, parent=parent)
    if messagebox.askyesno(
        "Exporter les preuves d'injection",
        "Voulez-vous exporter le journal détaillé et son résumé pour Hoymiles ?",
        parent=parent,
    ):
        try:
            exported = export_injection_evidence()
            if exported is not None:
                csv_path, summary_path = exported
                messagebox.showinfo(
                    "Export terminé",
                    f"Journal CSV :\n{csv_path}\n\nRésumé :\n{summary_path}",
                    parent=parent,
                )
        except Exception as exc:
            messagebox.showerror("Export impossible", str(exc), parent=parent)


def draw_hoymiles_comparison():
    """Affiche côte à côte l'estimation DTU/DDSU et la mesure Linky/Dinky."""
    if not showing_bilan or not showing_comparison:
        return
    now = datetime.now()
    labels, production, ddsu_import, ddsu_hc, ddsu_hp, start = hoymiles_ddsu_energy_series(bilan_period, now)
    # Cette seule série utilise le Dinky : elle est volontairement séparée de
    # l'estimation Hoymiles afin de rendre l'écart contrôlable visuellement.
    _, _, linky_import, linky_hc, linky_hp, _, linky_source, _ = automatic_energy_series(bilan_period, now)
    real_reading = real_edf_month_totals(now)
    real_linky_hc = sum(linky_hc)
    real_linky_hp = sum(linky_hp)
    real_note = ""
    if real_reading is not None and bilan_period in ("mois", "annee"):
        real_hc, real_hp, _, _ = real_reading
        current_bucket = now.day - 1 if bilan_period == "mois" else now.month - 1
        real_linky_hc, real_linky_hp = real_hc, real_hp
        if bilan_period == "annee":
            linky_hc[current_bucket] = real_hc
            linky_hp[current_bucket] = real_hp
        else:
            real_note = " — relevé mensuel cumulé, non réparti artificiellement par jour"
        linky_import = [hc_value + hp_value for hc_value, hp_value in zip(linky_hc, linky_hp)]
    comparison_ax.clear()
    comparison_ax.set_facecolor((1, 1, 1, 0.40))
    positions = list(range(len(labels)))
    comparison_ax.bar([pos - 0.25 for pos in positions], production, width=0.22,
        color=PV_COLOR, label="Production PV")
    comparison_ax.bar(positions, ddsu_import, width=0.22,
        color="#60a5fa", label="Estimation achat DDSU")
    comparison_ax.bar([pos + 0.25 for pos in positions], linky_import, width=0.22,
        color="#93c5fd", label="Achat réel Linky/Dinky")
    comparison_ax.set_xticks(positions)
    comparison_ax.set_xticklabels(labels, rotation=0 if len(labels) <= 12 else 60,
                                  ha="right" if len(labels) > 12 else "center")
    comparison_ax.set_ylabel("Énergie (kWh)")
    comparison_ax.grid(axis="y", color="#dbe3ef", linewidth=0.7)
    comparison_ax.set_axisbelow(True)
    comparison_ax.spines["top"].set_visible(False)
    comparison_ax.spines["right"].set_visible(False)
    comparison_ax.legend(loc="lower left", bbox_to_anchor=(0.0, 1.01), frameon=False, ncol=3,
                         borderaxespad=0.0, fontsize=9)
    comparison_ax.set_title(f"Comparatif énergie — Hoymiles / Linky — v{VERSION}", loc="left", fontsize=14, pad=82)
    total_ddsu = sum(ddsu_import)
    total_linky = real_linky_hc + real_linky_hp if real_reading is not None and bilan_period in ("mois", "annee") else sum(linky_import)
    difference = total_ddsu - total_linky
    relative_error = abs(difference) / total_linky * 100 if total_linky > 0 else float("nan")
    tariffs = CONFIG["tarifs_edf"]
    hp_price = float(tariffs.get("hp_eur_kwh", 0.0) or 0.0)
    hc_price = float(tariffs.get("hc_eur_kwh", 0.0) or 0.0)
    daily_subscription = float(tariffs.get("abonnement_journalier_eur", tariffs.get("abonnement_mensuel_eur", 0.0)) or 0.0)
    subscription = subscription_series(bilan_period, start, now, len(labels), daily_subscription)
    if real_reading is not None and bilan_period in ("mois", "annee"):
        if bilan_period == "mois":
            subscription = replace_total(subscription, real_reading[2], now.day - 1)
        else:
            subscription[now.month - 1] = real_reading[2]
    subscription_total = sum(subscription)
    ddsu_cost = sum(ddsu_hp) * hp_price + sum(ddsu_hc) * hc_price + subscription_total
    linky_cost = real_linky_hp * hp_price + real_linky_hc * hc_price + subscription_total
    direction = 1 if tariffs.get("ddsu_import_positif", True) else -1
    instant_ddsu = max(0.0, direction * float(grid_power[-1])) if grid_power else float("nan")
    instant_linky = float(linky_power[-1]) if linky_power and linky_power[-1] == linky_power[-1] else float("nan")
    if instant_ddsu == instant_ddsu and instant_linky == instant_linky:
        instant_line = f"Écart instantané DDSU ↔ Linky : {instant_ddsu - instant_linky:+.0f} W"
    else:
        instant_line = "Écart instantané DDSU ↔ Linky : en attente"
    relative_line = f"Erreur relative ........... {relative_error:.1f} %" if relative_error == relative_error else \
                    "Erreur relative ........... —"
    comparison_details["message"] = (
        f"Période comparée : {start:%d/%m/%Y %H:%M} → {now:%d/%m/%Y %H:%M}\n"
        f"Version logiciel : {VERSION}\n\n"
        f"{instant_line}\n\n"
        f"Production PV (mesure DTU) ........ {sum(production):.2f} kWh\n"
        f"Consommation DDSU (estimation) .... {total_ddsu:.2f} kWh\n"
        f"Consommation Linky/Dinky (index) .. {total_linky:.2f} kWh\n\n"
        f"Écart ..................... {difference:+.2f} kWh\n"
        f"{relative_line}\n\n"
        f"Coût estimé DDSU .......... {ddsu_cost:.2f} €\n"
        f"Coût réel Linky ........... {linky_cost:.2f} €\n"
        f"(abonnement inclus : {subscription_total:.2f} €)\n"
        f"Source réelle : {linky_source}{real_note}\n"
        "Les totaux DTU et Linky sont deux mesures indépendantes."
    )
    comparison_cursor_data.update({
        "labels": labels,
        "production": production,
        "ddsu": ddsu_import,
        "linky": linky_import,
    })

def move_comparison_cursor(x, y):
    global last_bilan_cursor_key
    """Affiche les trois valeurs d'énergie de la période survolée."""
    if not showing_bilan or not showing_comparison or x is None or y is None or not comparison_ax.bbox.contains(x, y):
        if bilan_cursor_box.get_visible():
            bilan_cursor_box.set_visible(False)
            last_bilan_cursor_key = None
            fig.canvas.draw_idle()
        return
    labels = comparison_cursor_data["labels"]
    if not labels:
        return
    xdata = comparison_ax.transData.inverted().transform((x, y))[0]
    index = int(round(xdata))
    if not 0 <= index < len(labels):
        if bilan_cursor_box.get_visible():
            bilan_cursor_box.set_visible(False)
            last_bilan_cursor_key = None
            fig.canvas.draw_idle()
        return
    cursor_key = ("comparison", index)
    if last_bilan_cursor_key == cursor_key and bilan_cursor_box.get_visible():
        return
    xfig, _ = fig.transFigure.inverted().transform((x, y))
    if xfig > 0.65:
        bilan_cursor_box.set_ha("right")
        bilan_cursor_box.set_position((xfig - 0.012, 0.785))
    else:
        bilan_cursor_box.set_ha("left")
        bilan_cursor_box.set_position((xfig + 0.012, 0.785))
    bilan_cursor_box.set_text(
        f"{labels[index]}\n"
        f"Production PV    {comparison_cursor_data['production'][index]:.2f} kWh\n"
        f"DDSU estimé      {comparison_cursor_data['ddsu'][index]:.2f} kWh\n"
        f"Linky/Dinky réel {comparison_cursor_data['linky'][index]:.2f} kWh"
    )
    bilan_cursor_box.set_visible(True)
    last_bilan_cursor_key = cursor_key
    fig.canvas.draw_idle()

def show_comparison_details(event=None):
    """Montre le tableau chiffré sans masquer les barres du comparatif."""
    messagebox.showinfo("Détail comparaison", comparison_details["message"], parent=dialog_parent())

def toggle_hoymiles_comparison(event=None):
    """Bascule entre le bilan EDF réel et le comparatif indépendant Hoymiles."""
    global showing_comparison
    if not showing_bilan:
        return
    showing_comparison = not showing_comparison
    bilan_ax.set_visible(not showing_comparison)
    bilan_source_text.set_visible(not showing_comparison)
    bilan_cost_ax.set_visible(not showing_comparison)
    comparison_ax.set_visible(showing_comparison)
    bilan_cursor_box.set_visible(False)
    edf_reading_button.ax.set_visible(not showing_comparison)
    edf_cost_button.ax.set_visible(not showing_comparison)
    average_pv_button.ax.set_visible(not showing_comparison)
    surplus_button.ax.set_visible(not showing_comparison)
    comparison_details_button.ax.set_visible(showing_comparison)
    if showing_comparison:
        edf_cost_ax.set_position([0.001, 0.001, 0.001, 0.001])
        average_pv_ax.set_position([0.001, 0.001, 0.001, 0.001])
        surplus_ax.set_position([0.001, 0.001, 0.001, 0.001])
        # Deuxième ligne calée exactement sous Diagnostic et Capture.
        tariffs_ax.set_position([0.61, 0.805, 0.15, 0.042])
        comparison_details_ax.set_position([0.78, 0.805, 0.15, 0.042])
        # Trois actions basses de largeur identique et régulièrement espacées.
        comparison_ax_button.set_position([0.42, 0.145, 0.17, 0.048])
        bilan_button_ax.set_position([0.61, 0.145, 0.17, 0.048])
        export_ax.set_position([0.80, 0.145, 0.17, 0.048])
    else:
        tariffs_ax.set_position([0.42, 0.805, 0.18, 0.042])
        edf_cost_ax.set_position([0.63, 0.805, 0.18, 0.042])
        average_pv_ax.set_position([0.25, 0.145, 0.18, 0.048])
        surplus_ax.set_position([0.06, 0.145, 0.17, 0.048])
        comparison_details_ax.set_position([0.001, 0.001, 0.001, 0.001])
        comparison_ax_button.set_position([0.44, 0.145, 0.16, 0.048])
        bilan_button_ax.set_position([0.62, 0.145, 0.18, 0.048])
        export_ax.set_position([0.82, 0.145, 0.14, 0.048])
    comparison_button.label.set_text("Retour bilan EDF" if showing_comparison else "Estimation Hoymiles")
    if showing_comparison:
        draw_hoymiles_comparison()
    else:
        draw_bilan()
    fig.canvas.draw()

def open_tariffs(event=None):
    tariffs = CONFIG["tarifs_edf"]
    try:
        parent = dialog_parent()
        hp = simpledialog.askstring("Tarifs EDF", "Prix HP en €/kWh :", initialvalue=str(tariffs["hp_eur_kwh"]), parent=parent)
        if hp is None:
            return
        hc = simpledialog.askstring("Tarifs EDF", "Prix HC en €/kWh :", initialvalue=str(tariffs["hc_eur_kwh"]), parent=parent)
        if hc is None:
            return
        daily = simpledialog.askstring(
            "Tarifs EDF", "Abonnement journalier en euros :",
            initialvalue=str(tariffs.get("abonnement_journalier_eur", 0.63)), parent=parent
        )
        if daily is None:
            return
        ranges = simpledialog.askstring("Tarifs EDF", "Plages HC (ex. 22:00-06:00,13:00-15:00) :", initialvalue=str(tariffs["plages_hc"]), parent=parent)
        if ranges is None:
            return
        sense = simpledialog.askstring("Tarifs EDF", "DDSU : 1 = achat EDF positif, -1 = achat EDF négatif :", initialvalue="1" if tariffs.get("ddsu_import_positif", True) else "-1", parent=parent)
        if sense is None:
            return
        tariffs.update({
            "hp_eur_kwh": float_from_user(hp, "HP"),
            "hc_eur_kwh": float_from_user(hc, "HC"),
            "abonnement_journalier_eur": float_from_user(daily, "abonnement journalier"),
            "plages_hc": ranges.strip(),
            "ddsu_import_positif": float_from_user(sense, "sens DDSU") >= 0,
        })
        save_config()
        draw_bilan()
        fig.canvas.draw_idle()
    except Exception as exc:
        messagebox.showerror("Tarifs EDF", str(exc), parent=dialog_parent())

def open_real_edf_reading(event=None):
    """Enregistre un cumul EDF mensuel et le point de départ Dinky associé."""
    try:
        parent = dialog_parent()
        default_month = datetime.now().strftime("%Y-%m")
        month = simpledialog.askstring(
            "Relevé EDF réel", "Mois du relevé (AAAA-MM) :\nLe cumul commence le 1er jour du mois.",
            initialvalue=default_month, parent=parent
        )
        if month is None:
            return
        month = month.strip()
        datetime.strptime(month + "-01", "%Y-%m-%d")
        previous = CONFIG.setdefault("releves_edf", {}).get(month, {})
        hc = simpledialog.askstring(
            "Relevé EDF réel", "Consommation HC cumulée depuis le 1er du mois (kWh) :",
            initialvalue=str(previous.get("hc_kwh", "")), parent=parent
        )
        if hc is None:
            return
        hp = simpledialog.askstring(
            "Relevé EDF réel", "Consommation HP cumulée depuis le 1er du mois (kWh) :",
            initialvalue=str(previous.get("hp_kwh", "")), parent=parent
        )
        if hp is None:
            return
        indexes, _ = read_dinky_energy_indexes()
        if indexes is None:
            indexes = latest_dinky_indexes() or {}
        try:
            daily_subscription = max(0.0, float(CONFIG.get("tarifs_edf", {}).get("abonnement_journalier_eur", 0.0) or 0.0))
        except (TypeError, ValueError):
            daily_subscription = 0.0
        automatic_subscription = automatic_month_subscription(datetime.now(), daily_subscription)
        CONFIG["releves_edf"][month] = {
            "hc_kwh": float_from_user(hc, "HC EDF réel"),
            "hp_kwh": float_from_user(hp, "HP EDF réel"),
            # Conservé pour compatibilité ; le tarif journalier calcule désormais
            # automatiquement le montant courant du mois.
            "abonnement_eur": float(previous.get("abonnement_eur", 0.0) or 0.0),
            "dinky_hc_index": float(indexes["hc"]) if "hc" in indexes else None,
            "dinky_hp_index": float(indexes["hp"]) if "hp" in indexes else None,
            "saisi_le": datetime.now().strftime("%d/%m/%Y %H:%M"),
        }
        save_config()
        if showing_bilan:
            draw_bilan()
        fig.canvas.draw_idle()
        messagebox.showinfo(
            "Relevé EDF enregistré",
            f"Relevé {month} enregistré.\n\nHC : {float_from_user(hc, 'HC'):.2f} kWh\n"
            f"HP : {float_from_user(hp, 'HP'):.2f} kWh\n"
            f"Abonnement automatique à ce jour : {automatic_subscription:.2f} €\n\n"
            "Avec le Dinky activé, les prochains index prolongent ce relevé sans double compte.",
            parent=parent,
        )
    except Exception as exc:
        messagebox.showerror("Relevé EDF réel", str(exc), parent=dialog_parent())

def style_final_button(button, active=False):
    """Conserve les boutons rectangulaires d'origine, avec texte noir lisible."""
    fill = "#bfdbfe" if active else "#eff6ff"
    button.ax.patch.set_visible(True)
    button.ax.patch.set_edgecolor("#1d4ed8")
    button.ax.patch.set_linewidth(0.85)
    button.ax.set_facecolor(fill)
    button.color = fill
    button.hovercolor = "#dbeafe"
    button._final_active = active
    button.label.set_color("#111827")
    button.label.set_fontsize(9.5)


def set_final_button_state(button, active):
    """Met à jour les boutons actifs tout en gardant leur forme rectangulaire."""
    fill = "#bfdbfe" if active else "#eff6ff"
    button.ax.set_facecolor(fill)
    button.color = fill
    button.hovercolor = "#dbeafe"
    button._final_active = active
    button.label.set_color("#111827")


period_buttons = {}
period_caption = fig.text(0.20, 0.285, "Période du bilan", ha="left", va="center", fontsize=9,
                          color="#334155", visible=False,
                          bbox=dict(boxstyle="round,pad=0.25", facecolor="white", edgecolor="#dbe3ef", alpha=0.72))

history_buttons = {}
history_view = "direct"
history_caption = fig.text(0.17, 0.225, "Affichage production", ha="left", va="center", fontsize=9,
                           color="#334155", visible=False,
                           bbox=dict(boxstyle="round,pad=0.25", facecolor="white", edgecolor="#dbe3ef", alpha=0.72))

def apply_history_view():
    """Cadre le graphique production sur la période demandée."""
    if not times:
        return
    # La dernière mesure est la référence. Le délai d'une minute entre deux
    # lectures ne doit pas empêcher le retour immédiat au suivi direct.
    end = max(times[-1], datetime.now())
    if history_view == "direct":
        start = end - timedelta(hours=DIRECT_WINDOW_HOURS)
    elif history_view == "24h":
        start = end - timedelta(hours=24)
    elif history_view == "hier":
        end = end.replace(hour=0, minute=0, second=0, microsecond=0)
        start = end - timedelta(days=1)
    else:
        start = times[0]
    if start == end:
        end = start + timedelta(minutes=1)
    # Désactive explicitement l'ajustement automatique : sinon Matplotlib peut
    # réafficher tout l'historique après la mise à jour des courbes.
    ax.set_autoscalex_on(False)
    ax.set_xlim(mdates.date2num(start), mdates.date2num(end), auto=False)

def refresh_history_buttons():
    history_caption.set_visible(not showing_bilan)
    for view, button in history_buttons.items():
        button.ax.set_visible(not showing_bilan)
        set_final_button_state(button, view == history_view)

def set_history_view(view):
    global history_view, follow_now
    history_view = view
    follow_now = view == "direct"
    refresh_history_buttons()
    redraw()
    apply_history_view()
    # draw() est volontairement immédiat : le changement de période doit être
    # visible au clic, sans attendre le cycle de lecture du DTU.
    fig.canvas.draw()

def refresh_period_buttons():
    period_caption.set_visible(showing_bilan)
    for period, button in period_buttons.items():
        button.ax.set_visible(showing_bilan)
        set_final_button_state(button, period == bilan_period)

def set_bilan_period(period):
    global bilan_period
    bilan_period = period
    refresh_period_buttons()
    if showing_comparison:
        draw_hoymiles_comparison()
    else:
        draw_bilan()
    fig.canvas.draw_idle()

def toggle_bilan(event=None):
    global showing_bilan, showing_comparison
    showing_bilan = not showing_bilan
    if not showing_bilan:
        showing_comparison = False
    ax.set_visible(not showing_bilan)
    limit_ax.set_visible(not showing_bilan)
    bilan_ax.set_visible(showing_bilan and not showing_comparison)
    bilan_cost_ax.set_visible(showing_bilan and not showing_comparison)
    comparison_ax.set_visible(showing_bilan and showing_comparison)
    bilan_source_text.set_visible(showing_bilan and not showing_comparison)
    dashboard_title.set_visible(not showing_bilan)
    dashboard_subtitle.set_visible(not showing_bilan)
    dashboard_independence_notice.set_visible(not showing_bilan)
    main_chart_legend.set_visible(not showing_bilan)
    equipment_button_ax.set_visible(not showing_bilan)
    battery_button_ax.set_visible(not showing_bilan)
    network_live_label.set_visible(not showing_bilan and equipment_enabled("shelly"))
    cursor_line.set_visible(False)
    cursor_dot.set_visible(False)
    cursor_box.set_visible(False)
    bilan_cursor_box.set_visible(False)
    bilan_button.label.set_text("Suivi production" if showing_bilan else "Bilan journalier")
    layout_bottom_actions()
    refresh_period_buttons()
    refresh_history_buttons()
    edf_reading_button.ax.set_visible(showing_bilan)
    edf_cost_button.ax.set_visible(showing_bilan)
    energy_analysis_button.ax.set_visible(showing_bilan and equipment_enabled("shelly"))
    average_pv_button.ax.set_visible(showing_bilan and not showing_comparison)
    surplus_button.ax.set_visible(showing_bilan and not showing_comparison and equipment_enabled("shelly"))
    comparison_button.ax.set_visible(showing_bilan and equipment_enabled("linky"))
    comparison_details_button.ax.set_visible(False)
    comparison_button.label.set_text("Estimation Hoymiles")
    if showing_bilan:
        draw_hoymiles_comparison() if showing_comparison else draw_bilan()
    fig.canvas.draw_idle()

def toggle_dtu_maintenance_pause(event=None):
    """Suspend/reprend uniquement les requetes de lecture vers le DTU.

    Le Dinky continue d'etre lu a chaque cycle : l'utilisateur peut donc
    verifier la puissance Linky et ses index pendant une operation de
    maintenance executee depuis S-Miles Cloud.
    """
    global dtu_maintenance_paused
    dtu_maintenance_paused = not dtu_maintenance_paused
    if dtu_maintenance_paused:
        maintenance_pause_button.label.set_text("Reprendre le DTU")
        maintenance_pause_button.ax.set_facecolor("#15803d")
        maintenance_pause_button.color = "#15803d"
        maintenance_pause_button.hovercolor = "#166534"
        set_connection_badge(connection_badges[0], "delayed", "● DTU pause maintenance")
        status_text.set_text(
            "Pause maintenance Hoymiles active — aucune lecture ni relance locale du DTU.\n"
            "Les équipements complémentaires activés restent lus ; cliquez sur « Reprendre le DTU » apres la maintenance."
        )
    else:
        maintenance_pause_button.label.set_text("Pause maintenance")
        maintenance_pause_button.ax.set_facecolor("#b45309")
        maintenance_pause_button.color = "#b45309"
        maintenance_pause_button.hovercolor = "#92400e"
        set_connection_badge(connection_badges[0], "delayed", "● DTU reprise demandee")
        status_text.set_text("Reprise du suivi DTU demandee — prochaine lecture au cycle suivant.")
    maintenance_pause_button.label.set_color("white")
    fig.canvas.draw_idle()


def open_mobile_dashboard(event=None):
    """Ouvre le tableau local et affiche les adresses utilisables sur téléphone."""
    if mobile_dashboard is None:
        messagebox.showwarning(
            "Tableau mobile",
            "Le module du tableau mobile n'est pas installé.",
            parent=dialog_parent(),
        )
        return
    if mobile_dashboard.error:
        messagebox.showerror(
            "Tableau mobile",
            f"Le serveur mobile n'a pas pu démarrer sur le port {mobile_dashboard.port}.\n\n"
            f"Détail : {mobile_dashboard.error}",
            parent=dialog_parent(),
        )
        return
    urls = mobile_dashboard.urls()
    remote = [url for url in urls if "//100." in url]
    message = (
        "Le tableau mobile est actif en lecture seule.\n\n"
        "Sur le Wi-Fi de la maison, ouvrez :\n"
        + "\n".join(url for url in urls if "//100." not in url and "127.0.0.1" not in url)
    )
    if remote:
        message += "\n\nDepuis l'extérieur avec Tailscale :\n" + "\n".join(remote)
    else:
        message += (
            "\n\nTailscale n'est pas encore détecté. Après son installation, "
            "utilisez l'adresse 100.x affichée par Tailscale avec le port "
            f"{mobile_dashboard.port}."
        )
    messagebox.showinfo("Lecture à distance", message, parent=dialog_parent())
    # Ouvrir le navigateur seulement après fermeture du message : sous Windows,
    # Chrome passait sinon devant la fenêtre contenant les adresses à recopier.
    webbrowser.open(urls[0])


def current_month_energy_analysis():
    """Analyse le mois en cours à partir des tableaux déjà chargés en mémoire."""
    if analyse_period is None:
        raise RuntimeError("Le module d'analyse énergétique n'est pas installé.")
    now = datetime.now()
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return analyse_period(
        times, ac_power, shelly_a_power, shelly_b_power, start, now,
        export_positive=bool(CONFIG.get("shelly", {}).get("grid_export_positive", False)),
    )


def open_energy_analysis(event=None):
    """Affiche provenance, qualité et simulation, sans aucune commande réseau."""
    if equipment_enabled("battery") or equipment_enabled("shelly2"):
        battery_monitor.open_window(dialog_parent())
        return
    parent = dialog_parent()
    try:
        analysis = current_month_energy_analysis()
        simulations = simulate_batteries(analysis)
    except Exception as exc:
        messagebox.showerror("Analyse énergie", str(exc), parent=parent)
        return
    if not analysis["samples"]:
        messagebox.showinfo("Analyse énergie", "Aucune mesure exploitable pour le mois en cours.", parent=parent)
        return

    dialog = tk.Toplevel(parent)
    dialog.title("Analyse énergie - lecture seule")
    dialog.geometry("760x560")
    dialog.minsize(690, 500)
    dialog.transient(parent)
    frame = ttk.Frame(dialog, padding=18)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="Analyse du mois en cours", font=("Arial", 16, "bold")).pack(anchor="w")
    ttk.Label(
        frame,
        text=(
            f"Production {analysis['production_kwh']:.2f} kWh   |   Consommation {analysis['consumption_kwh']:.2f} kWh   |   "
            f"Achat {analysis['import_kwh']:.2f} kWh   |   Injection {analysis['export_kwh']:.2f} kWh"
        ),
    ).pack(anchor="w", pady=(8, 3))
    ttk.Label(
        frame,
        text=(
            f"Qualité complète Shelly : {analysis['coverage_pct']:.1f} %   |   Production DTU réelle : "
            f"{analysis['dtu_coverage_pct']:.1f} %   |   Secours Shelly : {analysis['backup_pct']:.1f} %   |   "
            f"Séquences DTU indisponibles : {analysis['dtu_outages']}"
        ),
        wraplength=710,
    ).pack(anchor="w", pady=(0, 12))
    ttk.Label(frame, text="Simulation batterie", font=("Arial", 12, "bold")).pack(anchor="w")
    columns = ("capacity", "captured", "avoided", "export", "cycles")
    table = ttk.Treeview(frame, columns=columns, show="headings", height=6)
    for key, label, width in (
        ("capacity", "Capacité", 95), ("captured", "Surplus capté", 125),
        ("avoided", "Achat évité", 125), ("export", "Injection restante", 150),
        ("cycles", "Cycles équiv.", 110),
    ):
        table.heading(key, text=label)
        table.column(key, width=width, anchor="center")
    for item in simulations:
        table.insert("", "end", values=(
            f"{item['capacity_kwh']:.1f} kWh", f"{item['captured_kwh']:.2f} kWh",
            f"{item['avoided_import_kwh']:.2f} kWh", f"{item['remaining_export_kwh']:.2f} kWh",
            f"{item['equivalent_cycles']:.1f}",
        ))
    table.pack(fill="x", pady=(6, 10))
    ttk.Label(
        frame,
        text=(
            "Hypothèses : batterie vide au début, rendement aller-retour 90 %, charge/décharge limitée à 2 000 W. "
            "Résultats indicatifs pour comparer les tailles ; aucune commande n'est envoyée aux appareils."
        ),
        wraplength=710,
    ).pack(anchor="w", pady=(0, 12))

    def save_pdf():
        suggested = f"rapport_solaire_{analysis['start']:%Y-%m}.pdf"
        path = filedialog.asksaveasfilename(
            title="Enregistrer le rapport mensuel", defaultextension=".pdf",
            filetypes=[("Document PDF", "*.pdf")], initialfile=suggested, parent=dialog,
        )
        if not path:
            return
        try:
            create_monthly_pdf(path, analysis, simulations, title="Rapport mensuel solaire - lecture seule")
            messagebox.showinfo("Rapport mensuel", f"Rapport créé :\n{path}", parent=dialog)
        except Exception as exc:
            messagebox.showerror("Rapport mensuel", str(exc), parent=dialog)

    footer = ttk.Frame(frame)
    footer.pack(side="bottom", fill="x")
    ttk.Button(footer, text="Créer le PDF mensuel", command=save_pdf).pack(side="left")
    ttk.Button(footer, text="Fermer", command=dialog.destroy).pack(side="right")


tariffs_ax = plt.axes([0.31, 0.145, 0.18, 0.048])
tariffs_button = Button(tariffs_ax, "Tarifs EDF", color="#64748b", hovercolor="#475569")
tariffs_button.label.set_color("white")
tariffs_button.on_clicked(open_tariffs)

edf_reading_ax = plt.axes([0.08, 0.145, 0.20, 0.048])
edf_reading_button = Button(edf_reading_ax, "Ajout manuel relevé EDF", color="#0f766e", hovercolor="#115e59")
edf_reading_button.label.set_color("white")
edf_reading_button.on_clicked(open_real_edf_reading)
edf_reading_ax.set_visible(False)

# Les trois actions du bilan partagent une même ligne, sous les actions
# Diagnostic / Capture : aucun bouton ne se recouvre à fenêtre réduite.
edf_cost_ax = plt.axes([0.63, 0.805, 0.18, 0.042], zorder=25)
edf_cost_button = Button(edf_cost_ax, "Coût EDF réel", color="#0f766e", hovercolor="#115e59")
edf_cost_button.label.set_color("white")
edf_cost_button.on_clicked(show_real_edf_cost)
edf_cost_ax.set_visible(False)

energy_analysis_ax = plt.axes([0.82, 0.805, 0.16, 0.042], zorder=25)
energy_analysis_button = Button(energy_analysis_ax, "Rapport + batterie", color="#0f766e", hovercolor="#115e59")
energy_analysis_button.label.set_color("white")
energy_analysis_button.on_clicked(open_energy_analysis)
energy_analysis_ax.set_visible(False)

# Information synthétique : la moyenne est affichée à la demande, sans
# alourdir le graphique ni masquer les valeurs instantanées.
average_pv_ax = plt.axes([0.25, 0.145, 0.18, 0.048], zorder=25)
average_pv_button = Button(average_pv_ax, "Moyenne PV et achat\nréseau / jour", color="#eff6ff", hovercolor="#dbeafe")
average_pv_button.on_clicked(show_daily_pv_and_consumption_average)
average_pv_ax.set_visible(False)

# Le surplus Shelly est volontairement séparé du bilan EDF : il représente
# l'énergie injectée, utile pour dimensionner une batterie, pas une économie
# déjà réalisée.
surplus_ax = plt.axes([0.06, 0.145, 0.17, 0.048], zorder=25)
surplus_button = Button(surplus_ax, "Surplus solaire / jour", color="#eff6ff", hovercolor="#dbeafe")
surplus_button.on_clicked(show_daily_shelly_surplus)
surplus_ax.set_visible(False)

comparison_details_ax = plt.axes([0.75, 0.815, 0.16, 0.042], zorder=25)
comparison_details_button = Button(comparison_details_ax, "Détail comparaison", color="#0f766e", hovercolor="#115e59")
comparison_details_button.label.set_color("white")
comparison_details_button.on_clicked(show_comparison_details)
comparison_details_ax.set_visible(False)

comparison_ax_button = plt.axes([0.45, 0.145, 0.16, 0.048], zorder=25)
comparison_button = Button(comparison_ax_button, "Estimation Hoymiles", color="#c2410c", hovercolor="#9a3412")
comparison_button.label.set_color("white")
comparison_button.on_clicked(toggle_hoymiles_comparison)
comparison_ax_button.set_visible(False)

# Le diagnostic reste volontairement au même endroit sur toutes les pages :
# il ouvre un rapport technique de lecture seule pour le SAV Hoymiles.
# Les actions restent groupées, sous les cartes de statut : elles ne masquent
# ni le titre ni l'infobulle du curseur quand la fenêtre est réduite.
maintenance_pause_ax = plt.axes([0.39, 0.875, 0.14, 0.042], zorder=30)
maintenance_pause_button = Button(maintenance_pause_ax, "Pause maintenance", color="#b45309", hovercolor="#92400e")
maintenance_pause_button.label.set_color("white")
maintenance_pause_button.on_clicked(toggle_dtu_maintenance_pause)

# Aide volontairement discrète : elle n'apparaît qu'au survol du bouton et
# rappelle que seule la lecture DTU est suspendue. Le Linky/Dinky reste suivi.
maintenance_tooltip = maintenance_pause_ax.annotate(
    "Pause les lectures et reconnexions du DTU.\n"
    "Les équipements complémentaires activés continuent d’être lus.\n"
    "À utiliser uniquement pendant une maintenance S-Miles.",
    xy=(0.5, 0.0), xycoords="axes fraction",
    xytext=(0, -10), textcoords="offset points",
    ha="center", va="top", fontsize=7.6, color="#334155",
    bbox=dict(boxstyle="round,pad=0.35", facecolor="#f8fafc", edgecolor="#94a3b8", alpha=0.96),
    annotation_clip=False, zorder=80,
)
maintenance_tooltip.set_visible(False)


def update_maintenance_tooltip(event):
    """Affiche l'aide de pause seulement quand la souris survole son bouton."""
    show = event.inaxes is maintenance_pause_ax
    if maintenance_tooltip.get_visible() != show:
        maintenance_tooltip.set_visible(show)
        fig.canvas.draw_idle()


def hide_maintenance_tooltip(event):
    if maintenance_tooltip.get_visible():
        maintenance_tooltip.set_visible(False)
        fig.canvas.draw_idle()


fig.canvas.mpl_connect("motion_notify_event", update_maintenance_tooltip)
fig.canvas.mpl_connect("figure_leave_event", hide_maintenance_tooltip)

diagnostic_ax = plt.axes([0.55, 0.875, 0.13, 0.042], zorder=30)
diagnostic_button = Button(diagnostic_ax, "Diagnostic DTU", color="#334155", hovercolor="#0f172a")
diagnostic_button.label.set_color("white")
diagnostic_button.on_clicked(open_dtu_diagnostic)

# Même position sur toutes les pages : facilite les captures destinées au support Hoymiles.
capture_ax = plt.axes([0.70, 0.875, 0.09, 0.042], zorder=30)
capture_button = Button(capture_ax, "Capture écran", color="#334155", hovercolor="#0f172a")
capture_button.label.set_color("white")
capture_button.on_clicked(capture_screen)

mobile_ax = plt.axes([0.80, 0.875, 0.10, 0.042], zorder=30)
mobile_button = Button(mobile_ax, "Lecture à distance", color="#0f766e", hovercolor="#115e59")
mobile_button.label.set_color("white")
mobile_button.on_clicked(open_mobile_dashboard)
capture_button.label.set_fontsize(8)
mobile_button.label.set_fontsize(8)
alarm_ax = plt.axes([0.91, 0.875, 0.07, 0.042], zorder=30)
alarm_button = Button(alarm_ax, "Alarmes", color="#b45309", hovercolor="#92400e")
alarm_button.label.set_color("white")
alarm_button.label.set_fontsize(8)
alarm_button.on_clicked(lambda event: open_settings(monitor, dialog_parent()))

bilan_button_ax = plt.axes([0.52, 0.145, 0.22, 0.048])
bilan_button = Button(bilan_button_ax, "Bilan journalier", color="#0ea5e9", hovercolor="#0284c7")
bilan_button.label.set_color("white")
bilan_button.on_clicked(toggle_bilan)

for position, (period, label) in enumerate((
    ("24h", "24 h"), ("semaine", "Semaine"), ("mois", "Mois"), ("annee", "Année"),
)):
    # Cette rangée est distincte de celle du suivi production. Même cachés,
    # les axes Matplotlib reçoivent les clics ; ils ne doivent donc jamais se
    # superposer.
    period_ax = plt.axes([0.30 + position * 0.105, 0.255, 0.095, 0.038], zorder=5)
    period_button = Button(period_ax, label, color="#0ea5e9" if period == bilan_period else "#64748b", hovercolor="#334155")
    period_button.label.set_color("white")
    period_button.on_clicked(lambda event, choice=period: set_bilan_period(choice))
    period_ax.set_visible(False)
    period_buttons[period] = period_button

for view, label, x, width in (
    ("direct", "Direct", 0.28, 0.10),
    ("24h", "24 h", 0.40, 0.10),
    ("hier", "Hier", 0.52, 0.10),
    ("historique", "Historique", 0.64, 0.15),
):
    history_ax = plt.axes([x, 0.205, width, 0.038], zorder=20)
    history_button = Button(history_ax, label, color="#0ea5e9" if view == history_view else "#64748b", hovercolor="#334155")
    history_button.label.set_color("white")
    history_button.on_clicked(lambda event, choice=view: set_history_view(choice))
    history_ax.set_visible(True)
    history_buttons[view] = history_button

export_ax = plt.axes([0.77, 0.145, 0.16, 0.048])
export_button = Button(export_ax, "Exporter CSV", color="#475569", hovercolor="#334155")
export_button.label.set_color("white")
export_button.on_clicked(export_history)

# Version finale : les actions gardent exactement les mêmes fonctions,
# avec une surface visuelle cohérente.
style_final_button(tariffs_button)
style_final_button(edf_reading_button)
style_final_button(edf_cost_button)
style_final_button(energy_analysis_button)
style_final_button(average_pv_button)
# Le libellé de ce bouton comporte deux lignes : on le descend légèrement
# afin qu'il reste bien centré dans son cadre.
average_pv_button.label.set_position((0.5, 0.43))
style_final_button(surplus_button)
surplus_button.label.set_position((0.5, 0.5))
style_final_button(comparison_details_button)
style_final_button(comparison_button)
style_final_button(diagnostic_button)
style_final_button(capture_button)
style_final_button(mobile_button)
style_final_button(bilan_button, active=True)
style_final_button(export_button)
for period, button in period_buttons.items():
    style_final_button(button, active=period == bilan_period)
for view, button in history_buttons.items():
    style_final_button(button, active=view == history_view)

def layout_bottom_actions():
    """Aligne les actions selon la page, sans laisser de vide inutile."""
    if showing_bilan:
        # Ligne haute : uniquement les actions liées à EDF.
        edf_reading_ax.set_position([0.08, 0.805, 0.20, 0.042])
        tariffs_ax.set_position([0.30, 0.805, 0.16, 0.042])
        edf_cost_ax.set_position([0.48, 0.805, 0.16, 0.042])
        energy_analysis_ax.set_position([0.66, 0.805, 0.22, 0.042])
        # Ligne basse : analyse et navigation.
        surplus_ax.set_position([0.04, 0.145, 0.18, 0.048])
        average_pv_ax.set_position([0.24, 0.145, 0.18, 0.048])
        comparison_ax_button.set_position([0.44, 0.145, 0.16, 0.048])
        if showing_comparison:
            surplus_ax.set_position([0.001, 0.001, 0.001, 0.001])
            average_pv_ax.set_position([0.001, 0.001, 0.001, 0.001])
            edf_cost_ax.set_position([0.001, 0.001, 0.001, 0.001])
            energy_analysis_ax.set_position([0.001, 0.001, 0.001, 0.001])
            tariffs_ax.set_position([0.61, 0.805, 0.15, 0.042])
            comparison_details_ax.set_position([0.78, 0.805, 0.15, 0.042])
            comparison_ax_button.set_position([0.42, 0.145, 0.17, 0.048])
            bilan_button_ax.set_position([0.61, 0.145, 0.17, 0.048])
            export_ax.set_position([0.80, 0.145, 0.17, 0.048])
        else:
            edf_cost_ax.set_position([0.63, 0.805, 0.18, 0.042])
            comparison_details_ax.set_position([0.001, 0.001, 0.001, 0.001])
            bilan_button_ax.set_position([0.62, 0.145, 0.18, 0.048])
            export_ax.set_position([0.82, 0.145, 0.14, 0.048])
    else:
        # Un axe masqué peut tout de même capter les clics Matplotlib : on le
        # retire physiquement du graphique de production.
        edf_cost_ax.set_position([0.001, 0.001, 0.001, 0.001])
        energy_analysis_ax.set_position([0.001, 0.001, 0.001, 0.001])
        average_pv_ax.set_position([0.001, 0.001, 0.001, 0.001])
        surplus_ax.set_position([0.001, 0.001, 0.001, 0.001])
        comparison_ax_button.set_position([0.001, 0.001, 0.001, 0.001])
        comparison_details_ax.set_position([0.001, 0.001, 0.001, 0.001])
        tariffs_ax.set_position([0.18, 0.145, 0.18, 0.048])
        bilan_button_ax.set_position([0.40, 0.145, 0.22, 0.048])
        export_ax.set_position([0.66, 0.145, 0.16, 0.048])

layout_bottom_actions()
refresh_history_buttons()

def equipment_status(linky_status, index_status, shelly_status):
    return " — ".join(
        ([f"Linky : {linky_status} — {index_status}"] if equipment_enabled("linky") else [])
        + ([f"Shelly : {shelly_status}"] if equipment_enabled("shelly") else []))


def update(_):
    global last_success, dtu_failures, dtu_failure_since, last_dtu_wifi_recovery, last_ddsu_reference_grid_w
    battery_row, battery_error = battery_monitor.snapshot()
    if equipment_enabled("battery"):
        soc = battery_row.get("soc_pct")
        battery_button.label.set_text("Batterie —" if soc is None else f"Batterie {soc:.0f} %")
    linky_started = monotonic()
    try:
        # Le Linky reste utilisable même lorsque le DTU est temporairement indisponible.
        lky, linky_status = read_linky()
    except Exception as e:
        lky, linky_status = None, f"erreur Linky ({e})"
    linky_delay = monotonic() - linky_started
    if lky is not None:
        set_connection_badge(
            connection_badges[1], "delayed" if linky_delay > 3 else "online",
            "● Linky/Dinky délai important" if linky_delay > 3 else "● Linky/Dinky connecté",
        )
    elif "attente" in linky_status.lower():
        set_connection_badge(connection_badges[1], "delayed", "● Linky/Dinky en attente")
    else:
        set_connection_badge(connection_badges[1], "offline", "● Linky/Dinky hors ligne")

    shelly_started = monotonic()
    try:
        shelly_values, shelly_status = read_shelly_pro_em()
    except Exception as exc:
        shelly_values, shelly_status = None, f"erreur Shelly ({exc})"
    shelly_delay = monotonic() - shelly_started
    if shelly_values is not None:
        # Référence indépendante du DDSU. Elle évite de déclarer une absence
        # si la maison ne tire ni n'injecte réellement de puissance.
        last_ddsu_reference_grid_w = shelly_values[1]
        set_connection_badge(
            connection_badges[2], "delayed" if shelly_delay > 3 else "online",
            "● Shelly délai important" if shelly_delay > 3 else "● Shelly Pro EM connecté",
        )
        try:
            record_shelly_injection(datetime.now(), shelly_values[1])
        except Exception as exc:
            shelly_status = f"{shelly_status}; journal injection indisponible ({exc})"
    elif "désactivé" in shelly_status.lower() or "incomplète" in shelly_status.lower():
        set_connection_badge(connection_badges[2], "delayed", "● Shelly en attente")
    else:
        set_connection_badge(connection_badges[2], "offline", "● Shelly hors ligne")

    update_network_live_label(shelly_values, datetime.now())
    dinky_indexes = None
    dinky_index_status = "index non lu"
    linky_cfg = CONFIG.get("linky", {})
    if linky_cfg.get("enabled") and str(linky_cfg.get("mode", "")).lower() in ("dinky_http", "tasmota_http"):
        try:
            dinky_indexes, dinky_index_status = read_dinky_energy_indexes()
            if dinky_indexes is not None:
                append_linky_energy_indexes(datetime.now(), dinky_indexes)
        except Exception as exc:
            dinky_index_status = f"index Dinky indisponible ({exc})"

    # Mode reserve a la maintenance Hoymiles : aucune requete, aucun essai de
    # reconnexion Wi-Fi et aucune ecriture de mesure DTU ne sont executes.
    # Les index Dinky ont deja ete lus et sauvegardes juste au-dessus.
    if dtu_maintenance_paused:
        paused_at = datetime.now()
        paused_limit = power_limit[-1] if power_limit else DEFAULT_DTU_LIMIT_PCT
        record_smart_grid(paused_at)
        times.append(paused_at)
        ac_power.append(float("nan"))
        grid_power.append(float("nan"))
        power_limit.append(paused_limit)
        linky_power.append(float(lky) if lky is not None else float("nan"))
        shelly_a_power.append(float(shelly_values[0]) if shelly_values is not None else float("nan"))
        shelly_b_power.append(float(shelly_values[1]) if shelly_values is not None else float("nan"))
        with CSV_FILE.open("a", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
            writer.writerow({
                "date_heure": paused_at.strftime("%Y-%m-%d %H:%M:%S"),
                "production_ac_w": "",
                "reseau_ddsu_w": "",
                "consigne_w": round(paused_limit, 1),
                "linky_w": "" if lky is None else round(lky, 1),
                "shelly_a_w": "" if shelly_values is None else round(shelly_values[0], 1),
                "shelly_b_w": "" if shelly_values is None else round(shelly_values[1], 1),
            })
        monitor.record((ac_power[-1], linky_power[-1], shelly_a_power[-1], shelly_b_power[-1]))
        redraw()
        if follow_now:
            apply_history_view()
        set_connection_badge(connection_badges[0], "delayed", "● DTU pause maintenance")
        if lky is None:
            linky_card_txt = "LINKY DINKY\nEN ATTENTE"
            end_labels[3].set_text("Linky Dinky en attente")
        else:
            linky_card_txt = f"LINKY DINKY\n{lky:.0f} W (TIC)"
            end_labels[3].set_text(f"Linky Dinky {lky:.0f} W")
        live_cards[3].set_text(linky_card_txt)
        end_labels[0].set_text(f"Limite DTU  {safe_dtu_limit_pct(paused_limit):.0f} %")
        end_labels[1].set_text("Production PV  — pause")
        end_labels[2].set_text("Réseau DDSU  — pause")
        end_labels[3].set_text(f"Linky Dinky  {'—' if lky is None else f'{lky:.0f} W'}")
        status_text.set_text(
            "Pause maintenance Hoymiles active — DTU non interroge, aucune relance automatique.\n"
            f"{equipment_status(linky_status, dinky_index_status, shelly_status)}."
            + (f" — {injection_alert_message}" if injection_alert_message else "")
        )
        publish_mobile_snapshot("waiting")
        return (
            line_ac, line_grid, line_limit, line_linky, line_shelly_a, line_shelly_b, cursor_line, cursor_dot, cursor_box,
            *live_cards, status_text, *end_labels, *connection_badges,
        )

    dtu_started = monotonic()
    try:
        data = read_dtu()
        now = datetime.now()
        dtu_cached = bool(data.get("_cached"))
        cached_after_error = str(data.get("_cached_after_error", "")).strip()
        dtu_delay = monotonic() - dtu_started
        if not dtu_cached:
            # Seule une transaction réellement terminée réarme l'état DTU.
            last_success = now
            dtu_failure_since = None
            dtu_power_recovery.note_dtu_online()
            set_connection_badge(
                connection_badges[0], "delayed" if dtu_delay > 3 else "online",
                "● DTU délai important" if dtu_delay > 3 else "● DTU connecté",
            )
        elif cached_after_error:
            # Après un échec, on garde la dernière mesure connue sans faire
            # croire que le DTU vient de répondre. La prochaine tentative est
            # volontairement différée de cinq minutes.
            set_connection_badge(connection_badges[0], "delayed", "● DTU en attente — dernière mesure conservée")
        else:
            set_connection_badge(connection_badges[0], "online", "● DTU connecté — mesure conservée")

        source = data.get("_source", "wifi_direct")
        # La production globale passe de préférence par le pont Ethernet.
        # Les puissances par entrée ne sont pas publiées par tous les firmwares
        # Modbus : une lecture Wi-Fi locale, strictement en lecture seule,
        # complète alors les quatre cartes du tableau de bord.
        if source == "modbus_tcp":
            refresh_dtu_wifi_panels()
        else:
            panels = _panel_rows_from_dtu_payload(data)
            if len(panels) == 4:
                last_dtu_wifi_panels.update(state="online", timestamp=datetime.now().timestamp(), panels=panels,
                                            power_w=round(sum(row["power_w"] for row in panels), 1), source="wifi_direct")
        sgs = data["sgsData"][0]
        # Le DTU peut fournir la production sans fournir de mesure DDSU dans
        # la même réponse.  Le Shelly Pro EM est la référence réseau locale ;
        # une absence ponctuelle de ``meterData`` ne doit donc pas faire
        # perdre une production DTU valide ni créer un faux échec de lecture.
        meter_rows = data.get("meterData") or [{}]
        meter = meter_rows[0] if isinstance(meter_rows[0], dict) else {}
        # Selon le firmware, la puissance de production est soit à la racine
        # (dtuPower / activePower), soit dans sgsData. Les champs à zéro sont
        # omis par le DTU dans son JSON : la nuit, leur absence signifie donc 0 W.
        ac_raw = data.get("_modbus_pv_w", data.get("dtuPower", data.get("activePower", sgs.get("activePower", 0))))
        if source == "modbus_tcp":
            ac_raw = float(ac_raw) * 10
        ac = float(ac_raw) / 10
        # Certains firmwares ne renvoient temporairement que la valeur de phase.
        # Les deux champs représentent la même mesure sur cette installation monophasée.
        grid_raw = meter.get("phaseTotalPower", meter.get("phaseAPower"))
        if source == "modbus_tcp":
            grid = float("nan")
            limit_w = float(CONFIG.get("dtu_lan_limit_pct", DEFAULT_DTU_LIMIT_PCT))
        else:
            # Une réponse Wi-Fi partielle reste une réponse DTU utilisable :
            # le graphique laisse le DDSU vide et le tableau de bord continue
            # à employer le Shelly pour la puissance réseau.
            grid = float(grid_raw) if grid_raw is not None else float("nan")
            # Le champ Wi-Fi ``powerLimit`` fluctue suivant le firmware DTU
            # et peut même reprendre une puissance PV (500 %, 800 %, etc.).
            # Il ne s'agit pas d'une commande envoyée par ce programme. On
            # affiche donc la limite explicitement configurée dans S-Miles,
            # 110 % par défaut, comme le faisait la version macOS 7.0.4.
            limit_w = float(CONFIG.get("dtu_wifi_limit_pct", DEFAULT_DTU_LIMIT_PCT))
        control_state = surplus_controller.snapshot() if surplus_controller else {}
        measured_dtu = control_state.get("dtu", {})
        if measured_dtu.get("state") == "online" and datetime.now().timestamp()-measured_dtu.get("timestamp", 0) <= 45:
            limit_w = measured_dtu["limit_pct"]
        limit_w = safe_dtu_limit_pct(limit_w)
        limit_note = ""
        record_smart_grid(now)
        times.append(now)
        ac_power.append(ac)
        grid_power.append(grid)
        power_limit.append(limit_w)
        linky_power.append(float(lky) if lky is not None else float("nan"))
        shelly_a_power.append(float(shelly_values[0]) if shelly_values is not None else float("nan"))
        shelly_b_power.append(float(shelly_values[1]) if shelly_values is not None else float("nan"))

        with CSV_FILE.open("a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
            writer.writerow({
                "date_heure": now.strftime("%Y-%m-%d %H:%M:%S"),
                "production_ac_w": round(ac, 1),
                "reseau_ddsu_w": grid,
                "consigne_w": round(limit_w, 1),
                "linky_w": "" if lky is None else round(lky, 1),
                "shelly_a_w": "" if shelly_values is None else round(shelly_values[0], 1),
                "shelly_b_w": "" if shelly_values is None else round(shelly_values[1], 1),
            })

        monitor.record((ac_power[-1], linky_power[-1], shelly_a_power[-1], shelly_b_power[-1]))
        redraw()
        update_end_labels()

        if follow_now:
            apply_history_view()

        if lky is None:
            linky_card_txt = "LINKY DINKY\nEN ATTENTE"
        else:
            linky_card_txt = f"LINKY DINKY\n{lky:.0f} W (TIC)"
        live_cards[0].set_text(f"PRODUCTION PV\n{ac:.0f} W")
        live_cards[1].set_text(
            f"RÉSEAU DDSU\n{grid:+.0f} W" if source != "modbus_tcp" else f"RÉSEAU DDSU\n{ddsu_modbus_status}"
        )
        live_cards[2].set_text(
            f"LIMITE DTU\n{limit_w:.0f} %" if source != "modbus_tcp" else "LIMITE DTU\nN/D (Modbus)"
        )
        live_cards[3].set_text(linky_card_txt)

        mode = "suivi direct" if follow_now else "historique"
        dtu_reading_note = (
            "mesure conservée après erreur ; nouvel essai dans moins de 5 min"
            if cached_after_error else
            "mesure conservée ; lecture DTU espacée de 5 min" if dtu_cached else
            "réponse reçue"
        )
        status_text.set_text(
            f"Dernière mise à jour : {now:%d/%m/%Y %H:%M:%S} — DTU {HOST} connecté ({'Modbus TCP' if source == 'modbus_tcp' else 'Wi-Fi direct'}) — {dtu_reading_note} — échecs DTU : {dtu_failures}\n"
            f"Historique : {len(times)} mesures / {len(LOADED_HISTORY_FILES)} fichier(s) — {mode} — {equipment_status(linky_status, dinky_index_status, shelly_status)}{limit_note}"
            + (f" — {injection_alert_message}" if injection_alert_message else "")
        )
        publish_mobile_snapshot("online")
    except Exception as e:
        # Visible dans journalctl : indispensable pour distinguer un problème
        # de lecture DTU d'un simple basculement de secours vers le Shelly.
        print(f"Lecture DTU échouée : {e}", file=sys.stderr, flush=True)
        dtu_failures += 1
        failed_at = datetime.now()
        if dtu_failure_since is None:
            dtu_failure_since = failed_at
        recovery_note = ""
        recovery_cfg = CONFIG.get("dtu_wifi_recovery", {})
        try:
            delay_minutes = max(1, int(recovery_cfg.get("after_minutes", 30) or 30))
        except (TypeError, ValueError):
            delay_minutes = 30
        failure_seconds = (failed_at - dtu_failure_since).total_seconds()
        power_recovery_note = dtu_power_recovery.maybe_start(failure_seconds)
        if failure_seconds < 180:
            set_connection_badge(connection_badges[0], "delayed", "● DTU réponse intermittente")
        else:
            set_connection_badge(connection_badges[0], "offline", "● DTU hors ligne")

        # Le DTU peut cesser brièvement de répondre pendant sa synchronisation
        # S-Miles. Les lectures Dinky et Shelly réalisées au début du cycle
        # restent valides : elles doivent continuer à alimenter le graphique et
        # le CSV. Seules les valeurs réellement fournies par le DTU sont vides.
        failed_limit = power_limit[-1] if power_limit else DEFAULT_DTU_LIMIT_PCT
        record_smart_grid(failed_at)
        times.append(failed_at)
        ac_power.append(float("nan"))
        grid_power.append(float("nan"))
        power_limit.append(failed_limit)
        linky_power.append(float(lky) if lky is not None else float("nan"))
        shelly_a_power.append(float(shelly_values[0]) if shelly_values is not None else float("nan"))
        shelly_b_power.append(float(shelly_values[1]) if shelly_values is not None else float("nan"))
        with CSV_FILE.open("a", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
            writer.writerow({
                "date_heure": failed_at.strftime("%Y-%m-%d %H:%M:%S"),
                "production_ac_w": "",
                "reseau_ddsu_w": "",
                "consigne_w": round(failed_limit, 1),
                "linky_w": "" if lky is None else round(lky, 1),
                "shelly_a_w": "" if shelly_values is None else round(shelly_values[0], 1),
                "shelly_b_w": "" if shelly_values is None else round(shelly_values[1], 1),
            })
        monitor.record((ac_power[-1], linky_power[-1], shelly_a_power[-1], shelly_b_power[-1]))
        redraw()
        if follow_now:
            apply_history_view()
        live_cards[0].set_text("PRODUCTION PV\nINDISPONIBLE")
        live_cards[1].set_text("RÉSEAU DDSU\nINDISPONIBLE")
        live_cards[2].set_text(f"LIMITE DTU\n{safe_dtu_limit_pct(failed_limit):.0f} %")
        live_cards[3].set_text(
            "LINKY DINKY\nEN ATTENTE" if lky is None else f"LINKY DINKY\n{lky:.0f} W (TIC)"
        )
        end_labels[0].set_text(f"Limite DTU  {safe_dtu_limit_pct(failed_limit):.0f} %")
        end_labels[1].set_text("Production PV  — indisponible")
        end_labels[2].set_text("Réseau DDSU  — indisponible")
        end_labels[3].set_text(f"Linky Dinky  {'—' if lky is None else f'{lky:.0f} W'}")

        cooldown_elapsed = last_dtu_wifi_recovery is None or \
            (failed_at - last_dtu_wifi_recovery).total_seconds() >= delay_minutes * 60
        if failure_seconds >= delay_minutes * 60 and cooldown_elapsed:
            last_dtu_wifi_recovery = failed_at
            recovery_note = reconnect_dtu_wifi()
            record_dtu_wifi_recovery(
                f"DTU sans réponse depuis {int(failure_seconds)} s — {recovery_note}"
            )
        age = "jamais"
        if last_success is not None:
            age = f"{int((datetime.now() - last_success).total_seconds())} s"
        last_update = last_success.strftime("%d/%m/%Y %H:%M:%S") if last_success else "jamais"
        status_text.set_text(
            f"Dernière mise à jour : {last_update} — DTU sans réponse depuis {age} — échecs DTU : {dtu_failures}\n"
            f"{equipment_status(linky_status, dinky_index_status, shelly_status)} — erreur DTU : {str(e)[:110]}"
            + (f" — {injection_alert_message}" if injection_alert_message else "")
            + (f" — {recovery_note}" if recovery_note else "")
            + (f" — {power_recovery_note}" if power_recovery_note else "")
        )
        publish_mobile_snapshot("waiting" if failure_seconds < 180 else "offline")

    return (
        line_ac, line_grid, line_limit, line_linky, line_shelly_a, line_shelly_b, cursor_line, cursor_dot, cursor_box,
        *live_cards, status_text, *end_labels, *connection_badges,
    )

redraw()
def open_equipment_settings(event=None):
    window = tk.Toplevel(dialog_parent())
    window.title("Mes équipements")
    frame = ttk.Frame(window, padding=16)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="Configuration locale de cet ordinateur", font=("Arial", 14, "bold")).grid(row=0, column=0, columnspan=3, sticky="w")
    ttk.Label(frame, text="Cette fenêtre ne lit ni ne modifie les réglages du Raspberry Pi. Pour l’installation en service (6 panneaux), utilisez le tableau web du Raspberry.", wraplength=690).grid(row=1, column=0, columnspan=3, sticky="w", pady=(4, 12))
    fields = {}
    for row, (name, label) in enumerate((("linky", "Linky / Denky D4"), ("shelly", "Shelly Pro EM"), ("battery", "Batterie Zendure 2400 AC + Smart Meter"), ("shelly2", "Shelly EM Gen3 — production 2"), ("tp_link", "Alfa AWUS036NHA — Wi-Fi DTU"), ("hoymiles_proxy", "ESP32 — proxy Bluetooth Hoymiles"), ("esp_router", "ESP32 — routeur Wi-Fi solaire")), 2):
        active = tk.BooleanVar(value=pending_equipment.get(name, {}).get("enabled", equipment_enabled(name)))
        address = tk.StringVar(value=str(pending_equipment.get(name, {}).get("host", CONFIG.get(name, {}).get("host", ""))))
        ttk.Checkbutton(frame, text=label, variable=active).grid(row=row, column=0, sticky="w", pady=8)
        ttk.Label(frame, text="Adresse IP / nom réseau").grid(row=row, column=1, padx=8)
        ttk.Entry(frame, textvariable=address, width=25).grid(row=row, column=2)
        fields[name] = active, address
    complete = tk.BooleanVar(value=bool(CONFIG.get("production_complete", False)))
    ttk.Label(frame, text="Réglages des pinces Shelly uniquement. Le Smart Meter Zendure est associé à la batterie : il n’est pas un Shelly.").grid(row=9, column=0, columnspan=3, sticky="w")
    ttk.Checkbutton(frame, text="Toutes les lignes solaires sont mesurées par les Shelly", variable=complete).grid(row=10, column=0, columnspan=3, sticky="w")
    reverse1 = tk.BooleanVar(value=bool(CONFIG.get("shelly", {}).get("pv_reverse", False)))
    ttk.Checkbutton(frame, text="Inverser : pince A du Shelly Pro EM — départ solaire 1", variable=reverse1).grid(row=11, column=0, columnspan=3, sticky="w")
    reverse_grid = tk.BooleanVar(value=bool(CONFIG.get("shelly", {}).get("grid_export_positive", False)))
    ttk.Checkbutton(frame, text="Inverser : pince B du Shelly Pro EM — arrivée réseau EDF (achat ↔ injection)", variable=reverse_grid).grid(row=12, column=0, columnspan=3, sticky="w")
    reverse2 = tk.BooleanVar(value=bool(CONFIG.get("shelly2", {}).get("reverse", False)))
    ttk.Checkbutton(frame, text="Inverser : pince du Shelly EM Gen3 — départ solaire 2 / nouveaux panneaux", variable=reverse2).grid(row=13, column=0, columnspan=3, sticky="w")
    feedback = tk.StringVar(value="Repère : A = premier départ solaire, B = câble venant du réseau EDF, Gen3 = second départ solaire. Vérifiez le circuit avant toute intervention. Ces cases corrigent seulement le sens d’affichage : ne déplacez pas une pince sous tension.")
    ttk.Label(frame, textvariable=feedback, wraplength=520).grid(row=14, column=0, columnspan=3, sticky="w", pady=10)
    esp_status = tk.StringVar(value="Vérification des ESP32…")
    ttk.Label(frame, textvariable=esp_status, wraplength=650).grid(row=15, column=0, columnspan=3, sticky="w", pady=8)
    control_status = tk.StringVar(value="")
    ttk.Label(frame, textvariable=control_status, wraplength=650).grid(row=16, column=0, columnspan=3, sticky="w", pady=8)
    def refresh_state():
        if not window.winfo_exists():
            return
        if mobile_dashboard and mobile_dashboard.data_service:
            devices = mobile_dashboard.data_service.esp_cache or []
            esp_status.set("\n".join(f"{d['name']} : {' / '.join(d['hosts'])} — {'joignable' if d['connected'] else 'non joignable'}" for d in devices) or "Vérification des ESP32…")
        state = surplus_controller.snapshot() if surplus_controller else {}
        proxy = proxy_reader.snapshot()
        dtu = state.get("dtu", {})
        control_status.set(f"Gestion solaire locale : {'automatique' if state.get('commands_enabled') else 'arrêtée'} · {state.get('controlled_panels', 0)} panneaux\n"
                           f"Limite HMS lue : {proxy.get('limit_pct', '—')} % · limites DTU : {dtu.get('port_limits_pct', '—')}\n"+state.get('reason', 'En attente'))
        window.after(2000, refresh_state)
    def probe_devices():
        if mobile_dashboard and mobile_dashboard.data_service:
            while window_open[0]:
                mobile_dashboard.data_service.esp_devices()
                __import__('time').sleep(15)
    window_open = [True]
    window.bind("<Destroy>", lambda event: window_open.__setitem__(0, False) if event.widget is window else None)
    __import__('threading').Thread(target=probe_devices, daemon=True).start()
    def toggle_solar():
        state = surplus_controller.snapshot() if surplus_controller else {}
        dashboard_ui_action('surplus_control', {'enabled': not state.get('commands_enabled', False)})
    ttk.Button(frame, text="Activer / arrêter la gestion locale", command=toggle_solar).grid(row=17, column=0, columnspan=2, sticky="w", pady=8)
    ttk.Button(frame, text="Tableau local et options batterie", command=lambda: __import__('webbrowser').open('http://127.0.0.1:8765/')).grid(row=17, column=2, sticky="e", pady=8)
    refresh_state()
    def save():
        for name, (active, address) in fields.items():
            if active.get() and not address.get().strip():
                feedback.set("Renseignez l’adresse de chaque équipement activé.")
                return
        try:
            # Write a copy: the running collector keeps its current configuration.
            data = json.loads(json.dumps(CONFIG))
            data["production_complete"] = complete.get()
            data.setdefault("shelly", {})["pv_reverse"] = reverse1.get()
            data.setdefault("shelly", {})["grid_export_positive"] = reverse_grid.get()
            data.setdefault("shelly2", {})["reverse"] = reverse2.get()
            for name, (active, address) in fields.items():
                data.setdefault(name, {}).update(enabled=active.get(), host=address.get().strip())
            CONFIG_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            CONFIG["production_complete"] = complete.get()
            CONFIG.setdefault("shelly", {})["pv_reverse"] = reverse1.get()
            CONFIG.setdefault("shelly", {})["grid_export_positive"] = reverse_grid.get()
            CONFIG.setdefault("shelly2", {})["reverse"] = reverse2.get()
            pending_equipment.update({name: {"enabled": active.get(), "host": address.get().strip()}
                                      for name, (active, address) in fields.items()})
            window.destroy()
            messagebox.showinfo("Équipements enregistrés", "Fermez puis relancez le logiciel pour appliquer vos réglages.", parent=dialog_parent())
        except OSError as exc:
            feedback.set(f"Enregistrement impossible : {exc}")
    ttk.Button(frame, text="Enregistrer", command=save).grid(row=17, column=2, sticky="e")

equipment_button_ax = plt.axes([0.82, 0.774, 0.13, 0.040])
equipment_button = Button(equipment_button_ax, "Équipements", color="#eff6ff", hovercolor="#bfdbfe")
equipment_button.on_clicked(open_equipment_settings)
battery_button_ax = plt.axes([0.46, 0.774, 0.14, 0.040])
battery_button = Button(battery_button_ax, "Batterie / PV 2", color="#eff6ff", hovercolor="#bfdbfe")
battery_button.on_clicked(lambda event: battery_monitor.open_window(dialog_parent()))
connection_badges[1].set_visible(equipment_enabled("linky"))
connection_badges[2].set_visible(equipment_enabled("shelly"))
end_labels[3].set_visible(equipment_enabled("linky"))
live_cards[3].set_visible(False)

update_end_labels()
if times:
    apply_history_view()
else:
    # Évite l'axe Matplotlib 31/12 -> 01/01 quand l'historique est neuf.
    now0 = datetime.now()
    ax.set_xlim(now0, now0.replace(second=0, microsecond=0) + __import__("datetime").timedelta(hours=2))
    fig.autofmt_xdate()

# Premier relevé avant d'ouvrir la fenêtre. Sur macOS/Tk, les minuteurs de
# démarrage peuvent être ignorés tant que la fenêtre n'a pas été activée ; un
# relevé Modbus prend ici quelques secondes mais garantit l'affichage direct
# des données dès l'ouverture.
# L'historique n'est jamais considéré comme un nouveau signe de vie.
for monitor_index in range(len(times) - 1, -1, -1):
    if has_measure((ac_power[monitor_index], linky_power[monitor_index],
                    shelly_a_power[monitor_index], shelly_b_power[monitor_index])):
        monitor.seed(times[monitor_index].timestamp())
        break
update(None)

# Puis une lecture chaque minute.
ani = None if WEB_ONLY else FuncAnimation(fig, update, interval=INTERVAL_MS, cache_frame_data=False)

def enable_full_window_resize():
    """Agrandit le canevas avec la fenÃªtre Tk, y compris aprÃ¨s un plein Ã©cran."""
    try:
        manager = plt.get_current_fig_manager()
        window = manager.window
        canvas_widget = manager.canvas.get_tk_widget()
        canvas_widget.pack_configure(fill="both", expand=True)
        last_size = [0, 0]

        def resize_to_window():
            width = window.winfo_width()
            toolbar = getattr(manager, "toolbar", None)
            toolbar_height = 0 if getattr(manager, "_hoymiles_toolbar_hidden", False) else (toolbar.winfo_height() if toolbar is not None else 0)
            height = window.winfo_height() - toolbar_height
            if width < 640 or height < 480:
                return
            if abs(width - last_size[0]) < 3 and abs(height - last_size[1]) < 3:
                return
            last_size[:] = [width, height]
            manager.resize(width, height)

        def on_configure(event):
            if event.widget is window:
                window.after_idle(resize_to_window)

        def toggle_fullscreen(event=None):
            window.attributes("-fullscreen", not bool(window.attributes("-fullscreen")))
            return "break"

        def leave_fullscreen(event=None):
            window.attributes("-fullscreen", False)

        window.bind("<Configure>", on_configure, add="+")
        window.bind("<F11>", toggle_fullscreen)
        window.bind("<Escape>", leave_fullscreen)

        def on_tk_motion(event):
            x = event.x
            y = canvas_widget.winfo_height() - event.y
            if showing_bilan:
                if showing_comparison:
                    move_comparison_cursor(x, y)
                else:
                    move_bilan_cursor(x, y)
                return
            if not times or not ax.bbox.contains(x, y):
                return
            xdata = ax.transData.inverted().transform((x, y))[0]
            x_values = mdates.date2num(times)
            index = bisect_left(x_values, xdata)
            if index >= len(x_values):
                index = len(x_values) - 1
            elif index > 0 and abs(x_values[index - 1] - xdata) < abs(x_values[index] - xdata):
                index -= 1
            show_cursor(index)

        canvas_widget.bind("<Motion>", on_tk_motion, add="+")
        window.after(200, resize_to_window)
    except Exception:
        pass

enable_full_window_resize()
alarm_notice = [None]

def refresh_alarm():
    state = monitor.snapshot()
    remote_recent = state["last_ping"] is not None and datetime.now().timestamp() - state["last_ping"] < 300
    color = "#dc2626" if state["active"] else "#15803d" if remote_recent else "#b45309"
    alarm_button.color = color
    alarm_button.ax.set_facecolor(color)
    alarm_button.label.set_text("ALARME" if state["active"] else "Alarmes")
    # La configuration s'ouvre uniquement sur clic volontaire du bouton Alarmes.
    # Le minuteur signale une panne par la couleur et un son, jamais une fenêtre.
    episode = ("alarm", state["last_measure"]) if state["active"] else None
    if episode is not None and episode != alarm_notice[0]:
        try:
            dialog_parent().bell()
        except Exception:
            pass
    alarm_notice[0] = episode
    fig.canvas.draw_idle()

def surplus_control_sample():
    # Compteur réseau local : une mesure absente ou ancienne bloque les commandes.
    host = str(CONFIG.get("smart_meter_grid", {}).get("host", "")).strip()
    if host:
        try:
            from smart_grid import read_grid
            grid = read_grid(host)
            battery, error = battery_monitor.snapshot()
            return {**grid, "battery": battery, "proxy": proxy_reader.snapshot()}
        except Exception:
            return {}
    # Conserver le fonctionnement des installations sans Smart Meter configuré.
    battery, error = battery_monitor.snapshot()
    values, status = read_shelly_pro_em()
    if values is None:
        return {}
    raw_grid = values[1]
    grid = -raw_grid if CONFIG.get("shelly", {}).get("grid_export_positive", False) else raw_grid
    return {"timestamp": datetime.now().timestamp(), "grid_w": grid,
            "battery": battery, "proxy": proxy_reader.snapshot()}

surplus_cfg = CONFIG.get("surplus_control", {})
# La lecture DTU utilise le Wi-Fi direct, mais la régulation des quatre
# panneaux du HMS-2000-4T passe par Modbus TCP sur l'Ethernet du nano-routeur.
# Les commandes restent opt-in dans la configuration et le contrôleur ramène
# les deux groupes à 100 % en cas de donnée ou de liaison incohérente.
control_enabled = bool(surplus_cfg.get("enabled", False))
external_dtu_commands = bool(
    surplus_cfg.get("dtu_enabled", False)
    and surplus_cfg.get("dtu_command_enabled", False)
)
native_dtu_panels = 4 if bool(surplus_cfg.get("dtu_enabled", False)) and not external_dtu_commands else 0
surplus_controller = SurplusController(proxy_reader, surplus_control_sample,
    enabled=control_enabled, rated_w=float(surplus_cfg.get("rated_w", 1000)),
    dtu=DtuControl(DTU_MODBUS_HOST, rated_w=float(surplus_cfg.get("dtu_rated_w", 2000)), lock=dtu_modbus_lock)
    if external_dtu_commands else None,
    native_panels=native_dtu_panels)
surplus_controller.start()
atexit.register(surplus_controller.stop)

# Lecture seule indépendante de la régulation : celle-ci peut rester en pause.
def _panel_readonly_worker():
    while True:
        sleep(60)
        try:
            refresh_dtu_wifi_panels()
        except Exception as exc:
            print("Lecture panneaux indisponible :", type(exc).__name__, flush=True)

threading.Thread(target=_panel_readonly_worker, daemon=True, name="panneaux-lecture").start()

alarm_timer = fig.canvas.new_timer(interval=5000)
alarm_timer.add_callback(refresh_alarm)
alarm_timer.start()
fig.canvas.mpl_connect("close_event", lambda event: monitor.stop())
if WEB_ONLY:
    try:
        while True:
            sleep(INTERVAL_MS / 1000.0)
            update(None)
    except KeyboardInterrupt:
        pass
    finally:
        monitor.stop()
else:
    plt.show()
