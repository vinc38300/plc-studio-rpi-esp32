## PLC Studio ESP32 3.5-33

### Paquets
- `rpi-plc-studio_3.5-33.deb` : studio (RPi et ESP32). Même code que le 3.5-31, sans `migrate_project.py` (script de conversion d'anciens projets multi-pages, plus utilisé) ; références de version de la documentation et du README corrigées.
- `rpi-plc_3.5-16-serveur.deb` : serveur RPi, inchangé.

### Reprise du studio classique (3.5-31)
- `ui/fbd_canvas.js` : titre de zone (cartouche) en grand, lisible même très dézoomé ; étiquette explicite dans l'en-tête des blocs `CONN` / `CONN_TX` / `CONN_RX`.
- `rpi_server/guest.py` ajouté aux paquets (page Invité), il manquait dans les 3.5-26 / 3.5-27.

## PLC Studio ESP32 3.5-30 (pré-version)

⚠️ **Testé sous MicroPython sur PC (faux `machine`, faux `network`, faux serveur Telegram, faux courtier MQTT). Pas encore validé sur une vraie carte.**

### Nouveautés — cible ESP32 (S3 / P4)
- **Réseau** : Ethernet filaire (RMII, W5500 en SPI), IP fixe, repli sur le Wi-Fi.
- **Entrées impulsionnelles** (`pulses`) : compteurs S0 et débitmètres par interruption, anti-rebond, remise à zéro par écriture du registre.
- **Interface web de la carte** : pages SCADA et synoptique du RPi servies par l'ESP32, avec les 39 routes qu'elles appellent.
- **Connexion** : cookie de session, mot de passe haché avant envoi, blocage après 5 échecs.
- **Services** : historique (en RAM), recettes, sauvegardes du programme, calibration, rapports HTML / CSV / JSON.
- **Page Invité** : sur le port web + 1, mêmes règles que sur le RPi.
- **Telegram** : alarmes, blocs `TELEGRAM` et `TELEGRAM_BTN`, commandes, rapport quotidien.
- **MQTT** : blocs `mqtt`, keepalive Venus OS.
- **Déploiement** : pages web et synoptique envoyés avec le programme, réglages faits sur la carte conservés, mise à niveau automatique d'un ancien runtime.
- **Dialogue ESP32** : IP fixe, Ethernet, impulsions, interface web, services (JSON).
- **Documentation** : section « Cible ESP32 » avec la procédure de premier chargement USB.

### Corrections
- Les blocs `prog_h` faisaient planter MicroPython (segfault) : corrigé, sans changement de comportement en CPython ni sur le RPi.
- `install-studio.sh` ne copiait pas le dossier `esp32/` : corrigé.
- Reprise de la version GIT : bloc `TELEGRAM_BTN`, page Invité, zoom du synoptique mobile.

### Paquets
- `rpi-plc-studio_3.5-30.deb` : studio (RPi et ESP32)
- `rpi-plc_3.5-16-serveur.deb` : serveur RPi, avec la page Invité et le bouton Telegram

### Non implémenté
E-mails, sondes DS18B20 (1-Wire), HTTPS, Socket.IO, historique persistant.

### À valider sur carte
Brochage ESP32-S3, Wi-Fi / NTP, Ethernet réel, interruptions d'impulsions, TLS vers Telegram, mémoire disponible, durée du scan, profil P4.

### Installation
```
sudo apt install ./rpi-plc-studio_3.5-30.deb
```
Ce paquet s'appelle `rpi-plc-studio` : il **remplace** le studio classique installé sur le même PC.
