"""Prépare le paquet autonome Raspberry Pi."""
from pathlib import Path
import re
import tarfile


ROOT = Path(__file__).resolve().parents[1]
OUTPUTS = ROOT / "outputs"


def version():
    source = (ROOT / "boite_noire_hoymiles.py").read_text(encoding="utf-8")
    return re.search(r'^VERSION\s*=\s*["\']([^"\']+)', source, re.MULTILINE).group(1)


def raspberry_archive():
    """Archive Raspberry autonome, sans réglage ni historique d'une installation."""
    release = version()
    target = OUTPUTS / f"3-RASPBERRY-Hoymiles-{release}-INSTALLATEUR.tar.gz"
    root_name = f"Hoymiles-{release}-Raspberry"
    required = [
        "boite_noire_hoymiles.py", "mobile_dashboard.py", "dashboard_data.py",
        "dashboard_ui.html", "autostart.py", "monitoring.py", "energy_analysis.py",
        "battery_monitor.py", "annual_edf_comparison.py", "smart_grid.py", "smart_grid_history.py", "surplus_simulation.py", "surplus_controller.py",
        "dtu_control.py", "tuya_relay.py", "ddsu_watchdog.py", "dtu_generation_watchdog.py", "PAIRER_HOYMILES.py", "hoymiles_proxy.py",
        "local_dtu_probe.py", "HOYMILES_BLE_LICENSE.txt", "requirements.txt", "fond_solaire.png",
        "icone_panneau_solaire.ico", "config.example.json", "README.md",
        f"RELEASE_NOTES_{release}.md", "raspberry-pi/README.md",
        "raspberry-pi/boite-noire-hoymiles.service.example",
        "raspberry-pi/solaire-network-recovery.sh",
        "raspberry-pi/solaire-network-recovery.service.example",
        "raspberry-pi/solaire-network-recovery.timer.example",
        "raspberry-pi/solaire-network.env.example",
        "raspberry-pi/VENTILATION.md",
        "raspberry-pi/INSTALLER_RASPBERRY.sh",
        "home_assistant/boite_noire_hoymiles.yaml",
    ]
    OUTPUTS.mkdir(exist_ok=True)
    with tarfile.open(target, "w:gz", format=tarfile.PAX_FORMAT) as archive:
        for name in required:
            path = ROOT / name
            if not path.is_file():
                raise FileNotFoundError(path)
            info = archive.gettarinfo(str(path), f"{root_name}/{name}")
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            info.mode = 0o755 if path.name == "INSTALLER_RASPBERRY.sh" else 0o644
            with path.open("rb") as handle:
                archive.addfile(info, handle)
    with tarfile.open(target, "r:gz") as archive:
        members = archive.getmembers()
        names = {member.name for member in members}
        installer = f"{root_name}/raspberry-pi/INSTALLER_RASPBERRY.sh"
        if installer not in names or not (archive.getmember(installer).mode & 0o111):
            raise RuntimeError("Installateur Raspberry absent ou non exécutable")
        forbidden_names = ("config_v5.json", ".csv", ".log", "surveillance.json")
        if any(any(token in member.name for token in forbidden_names) for member in members):
            raise RuntimeError("Donnée locale détectée dans l’archive Raspberry")
        # Les fichiers de configuration locale sont exclus ci-dessus : une
        # archive publique ne transporte donc ni historique ni réglage réseau
        # de l'installation qui l'a produite.
    return target


if __name__ == "__main__":
    print(raspberry_archive())
