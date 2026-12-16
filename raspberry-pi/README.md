# Raspberry Pi : collecteur web permanent recommandé

Cette édition fait tourner la collecte sur un Raspberry Pi relié au réseau de
la maison. Windows, macOS, Android et iOS consultent ensuite le même tableau
dans un navigateur. C'est la configuration recommandée pour une installation
permanente : le Raspberry collecte même lorsque les ordinateurs sont éteints.
Un seul collecteur doit être actif à la fois.

## Sécurité à respecter

- Garder le Raspberry, les téléphones et les ordinateurs sur un réseau privé.
- Ne jamais créer de redirection de port sur la box pour le port `8765`.
- Ne jamais activer **Tailscale Funnel**. Tailscale suffit pour l'accès
  extérieur chiffré.
- Utiliser un compte Tailscale distinct par personne et activer l'authentification
  à deux facteurs sur le compte qui administre le tailnet.
- Protéger les interfaces Wi-Fi des ESP32 et du routeur par WPA2/WPA3, avec des
  mots de passe différents de celui de la box.
- Conserver `config_v5.json`, les CSV, les jetons Tailscale et les mots de passe
  hors de Git. Ils ne doivent jamais être ajoutés ou envoyés sur GitHub.

Le serveur refuse les clients Internet publics dans son code : seuls loopback,
le LAN privé et les plages privées Tailscale sont acceptés. Cette protection ne
remplace pas les règles de la box et de Tailscale.

## Installation en une étape

Ces instructions visent Raspberry Pi OS 64 bits et Python 3.11 ou plus récent.
Téléchargez l’archive **[Raspberry Pi — installateur](https://github.com/rolliurs-jpg/Homlis-DTU-PRO-S/releases/latest/download/3-RASPBERRY-Hoymiles-7.0.66-INSTALLATEUR.tar.gz)** directement sur le Raspberry, puis exécutez :

```bash
cd ~/Downloads
tar -xzf 3-RASPBERRY-Hoymiles-7.0.66-INSTALLATEUR.tar.gz
cd Hoymiles-7.0.66-Raspberry
bash raspberry-pi/INSTALLER_RASPBERRY.sh
```

L’installateur demande le mot de passe administrateur uniquement pour installer
Python et activer le service au démarrage. Il ne demande ni ne transmet de mot
de passe Wi-Fi, et ne contient aucune adresse de votre réseau. Il installe le
logiciel dans `~/solaire`, préserve les données déjà présentes et crée une
configuration locale vierge dans `~/AppData/Local/BoiteNoireHoymiles/`.

Ouvrez ensuite `http://ADRESSE_DU_RASPBERRY:8765/`, allez dans **Équipements**
et activez uniquement les appareils réellement présents (DTU, Denky D4, Shelly,
batterie, TP-Link ou ESP32). Après l’enregistrement, relancez le service :

```bash
sudo systemctl restart boite-noire-hoymiles
```

Pour une installation depuis le code source GitHub, le même script est inclus :

```bash
git clone https://github.com/rolliurs-jpg/Homlis-DTU-PRO-S.git ~/solaire-source
cd ~/solaire-source
bash raspberry-pi/INSTALLER_RASPBERRY.sh
```

Sur Raspberry, l’encadré web indique **Démarrage du Raspberry Pi — Automatique** :
le service ci-dessus est déjà responsable du lancement au démarrage.
Il n’y a aucun choix Oui/Non à faire dans le tableau web.

## Reprise automatique après une coupure EDF

L’installateur active aussi une vérification toutes les deux minutes de
l’antenne Alfa (`wlan2`). Si elle n’est plus associée au réseau **Solaire
cabanon**, le Raspberry réutilise automatiquement son profil Wi-Fi enregistré.
Le service du tableau est relancé sans limite après une interruption ; aucune
intervention manuelle n’est nécessaire après le retour du courant.

Le routeur ESP32 du cabanon ne distribue pas d’adresse DHCP : renseignez une
adresse locale fixe, ainsi que les hôtes du routeur et du proxy Bluetooth,
avant de lancer l’installateur. Ces réglages restent locaux et ne doivent pas
être ajoutés à GitHub. L’antenne cabanon reste joignable sans modifier la
route Internet principale du Raspberry.

Pour appliquer cette protection sur une installation déjà en place, relancez
l’installateur depuis le dossier du projet :

```bash
cd ~/solaire
bash raspberry-pi/INSTALLER_RASPBERRY.sh
```

Puis contrôlez les deux protections :

```bash
systemctl is-active boite-noire-hoymiles
systemctl is-active solaire-network-recovery.timer
```

## Zéro-injection : contrôle externe volontaire via Modbus

Par défaut, le collecteur Raspberry reste en lecture seule. Le contrôle externe ne doit être activé qu’après validation des mesures et de la liaison Modbus TCP du DTU. Dans l’application Hoymiles, activez **Remote Control / Modbus Protocol** avec l’adresse `101`, puis activez la gestion solaire dans le tableau web.

Cette configuration peut désactiver la gestion DDSU native du DTU. Ne laissez pas les deux systèmes contrôler simultanément la même limite d’exportation. Le contrôleur externe conserve une petite marge d’achat réseau, n’agit qu’après confirmation du plein de la batterie et demande 100 % si une mesure ou liaison devient ancienne.

Pour les liaisons Wi-Fi physiques : la **TP-Link doit être branchée en USB 2.0** pour le Wi-Fi direct du DTU ; l’**Alfa doit être branchée en USB 3.0** pour le Wi-Fi solaire du cabanon. Ces deux liaisons ont des rôles différents et restent volontairement séparées.

L'installateur active aussi une vérification toutes les deux minutes. Si la clé
TP-Link du DTU (`wlan1`) se fige après une veille ou une coupure, elle désactive
la veille Wi-Fi, redémarre uniquement cette interface et réactive le profil
`dtu-direct-4p`. Si ce cycle logiciel échoue, le Raspberry réinitialise
automatiquement **la seule clé USB TP-Link**, au maximum une fois toutes les
30 minutes : c'est l'équivalent du débranchement/rebranchement manuel. Les
autres réseaux ne sont pas interrompus.

## Diagnostic local DTU, sans commande

Le script `local_dtu_probe.py` vérifie que le Raspberry peut lire un DTU via
son protocole Wi-Fi local. Il n'exécute que deux lectures (`is-encrypted` et
`get-real-data-new`) et ne modifie ni limite de puissance, ni réseau Wi-Fi, ni
configuration locale.

```bash
cd ~/solaire
./.venv/bin/python local_dtu_probe.py --host ADRESSE_DU_DTU
```

Le résultat attendu est `"state": "online"` avec les micro-onduleurs et leur
puissance. Une seule exécution suffit ; le test ne doit pas être lancé en
boucle.

## Connexion depuis les autres appareils

Le tableau utilise le port `8765`.

| Appareil | À la maison | À distance privée |
| --- | --- | --- |
| Windows / macOS | `http://IP_DU_RASPBERRY:8765/` | `http://IP_TAILSCALE_DU_RASPBERRY:8765/` |
| Android | Chrome, même adresse | Chrome + Tailscale, même adresse |
| iPhone / iPad | Safari, même adresse | Safari + Tailscale, même adresse |

Pour connaître l'adresse Tailscale du Raspberry :

```bash
tailscale ip -4
```

Si Tailscale n'est pas encore installé sur le Raspberry, installez-le puis
associez-le à votre réseau privé Tailscale :

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
```

Ouvrez le lien de connexion affiché, puis installez Tailscale sur chaque Mac,
PC, téléphone ou tablette avec le même compte. Hors de la maison, l'adresse à
ouvrir est `http://IP_TAILSCALE_DU_RASPBERRY:8765/`. Aucun port de la box ne
doit être ouvert.

Ajoutez ensuite la page à l'écran d'accueil depuis Chrome (Android) ou Safari
(iOS). Sur Android, Chrome propose **Installer l'application** ou **Ajouter à
l'écran d'accueil** dans le menu `⋮`. L'accès Tailscale reste privé et chiffré
; il ne demande aucun port ouvert sur Internet.

### Réseau et source du compteur

L'installation conserve par défaut les profils réseau et le fichier `/etc/solaire-network.env` existants. La configuration des interfaces dédiées est une opération distincte, proposée uniquement si l'installateur est lancé avec `SOLAR_CONFIGURE_NETWORK=yes` et les paramètres adaptés à l'installation.

La régulation utilise le Smart Meter Zendure quand `smart_meter_grid.host` est renseigné dans la configuration. Sans cette adresse, elle conserve le fonctionnement Shelly existant. Une mesure Zendure indisponible bloque les commandes ; elle ne bascule pas silencieusement sur le Shelly. Avant d'activer la gestion, valider la source et le sens des mesures pour l'installation concernée.
