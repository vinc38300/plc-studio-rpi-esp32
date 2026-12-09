# Déploiement ESP32 (S3 / P4) dans RPi-PLC Studio

Principe : **ajout pur**. Rien du déploiement RPi n'est modifié. Les projets existants gardent `target = rpi`.

**Précision importante** : il existe déjà deux moteurs — celui du studio (`core/plc_engine.py`, utilisé en simulation) et
celui du serveur RPi (classe `PLCEngine` de `rpi_server/server.py`, qui pilote les GPIO réels), tenus en parité
par votre journal `JOURNAL_PARITE_STUDIO_RPI.md`. L'ESP32 utilise le moteur **du studio**, *transformé au moment du
déploiement* en source MicroPython : ce n'est donc pas une troisième copie à maintenir à la main, mais la parité
ESP32 = simulation du studio est automatique ; la parité avec `server.py` reste celle que vous suivez déjà.

## Intégration dans le studio (deb 3.5-30)
- Menu **ESP32** : « Déployer vers ESP32… », « Cible du projet (RPi / ESP32)… », « 📡 Moniteur ESP32 en direct » et « ⏹ Arrêter le moniteur ». Le projet porte `target` (défaut `rpi`,
  donc les anciens projets s'ouvrent comme avant) et une section `esp32` (hôte, port, carte, pas de scan, nom d'hôte, SSID).
  Quand la cible est `esp32`, **F7 « Déployer »** ouvre le dialogue ESP32 ; sinon le chemin RPi est strictement inchangé.
- Dialogue : tester la carte, déployer (moteur transformé, HAL, serveur, configs : **seuls les fichiers modifiés** sont
  envoyés, vérifiés par md5, puis redémarrage et envoi du programme), exporter le runtime pour le premier flash USB.
- Premier flash d'une carte neuve : firmware MicroPython (>= 1.27 pour le P4), `Exporter le runtime…`, puis
  `mpremote connect auto cp -r <dossier>/. :` et `mpremote connect auto reset`. Ensuite tout passe par le réseau.
- Sécurité : jeton obligatoire pour déployer, redémarrer ou changer le programme ; les écritures opérateur (AV/DV/GPIO)
  peuvent être laissées sans jeton (option) pour le synoptique. Le jeton n'est mémorisé dans le projet que sur demande.
- `server.py` n'est **pas modifié**. `plc_engine.py` n'a reçu qu'un correctif sans effet en CPython (voir « Correctif prog_h »).
  Fichiers existants touchés : `core/project.py` (champs `target`/`esp32`), `ui/main_window.py` (menus, moniteur ESP32,
  aiguillage de F7, synoptique transmis au dialogue), `install-studio.sh` (copie du dossier `esp32/`).

## Premier chargement d'une carte neuve (USB, une seule fois)
1. Flasher MicroPython (≥ 1.27 pour le P4) : ESP32-S3 N16R8 = ESP32_GENERIC_S3 variante SPIRAM_OCT.
   `pip install esptool mpremote` ; `esptool.py --chip esp32s3 --port /dev/ttyACM0 erase_flash` puis
   `esptool.py --chip esp32s3 --port /dev/ttyACM0 write_flash -z 0x0 firmware.bin` (0x0 pour le S3, 0x2000 pour le P4 ; BOOT enfoncé
   si la carte n'est pas détectée ; groupe `dialout` sous Linux).
2. Studio : ESP32 > Déployer vers ESP32… : jeton, profil, Wi-Fi (SSID + mot de passe, non mémorisé), nom d'hôte, puis
   « Exporter le runtime… ».
3. `mpremote connect auto cp -r <dossier>/. :` puis `mpremote connect auto reset`.
4. Adresse IP : liste des clients de la box ou REPL (`mpremote connect auto repl`, `import network; network.WLAN().ifconfig()`).
   « Tester la carte » doit afficher `esp32-rt 0.2`, puis « Déployer ». Non testé sur carte réelle.

## Contenu
- `core/mpy_build.py` : transformateur CPython -> MicroPython (au déploiement, `plc_engine.py` n'est pas touché).
- `esp32/shims/` : `threading`, `typing`, `logging`, `traceback`, `datetime` (heure locale Europe/Paris + heure d'été), `statistics`.
- `resources/boards/*.json` : profils de cartes (RPi, ESP32-S3, ESP32-P4) déduits de `sortie_GPIO.sch`.
- `esp32/hal_esp32.py` : pilote matériel (broches via le profil de carte, relais actifs bas relâchés dès l'init, entrées
  avec pull-up, ADS1115 en I²C via un faux `smbus` qui réutilise les conversions NTC/PT100 du moteur, watchdog,
  état sûr = relais relâchés).
- `esp32/runtime.py` : assemblage moteur + HAL + démarrage (sera copié en `main.py`).
- `tests/esp32_parity/` : banc de parité (mêmes scénarios sur le moteur CPython et le moteur transformé sous MicroPython),
  faux `machine` (`fake_machine.py`) et test de bout en bout du HAL (`test_hal.py`), test du pas réel (`test_dt.py`).

## Adaptations faites par la transformation (toutes testées)
f-strings -> `str.format` ; annotations de type retirées ; `{**a, **b}` -> fusion de dicts ; `time.monotonic` -> compteur
sans débordement ; `os.path.*`, `makedirs`, `replace` -> équivalents MicroPython ; `os.fsync` retiré ; `open(encoding=)`
et options de `json.dump` retirés ; `collections.deque` -> file simple ; `compile()`/`exec()` mis en cache (un PYBLOCK
n'est plus recompilé à chaque scan) ; **`sort`/`sorted` rendus stables** (le tri de MicroPython ne l'est pas, ce qui
changeait l'ordre d'exécution des blocs).

## Résultats mesurés (MicroPython 1.22 unix, programme v5_14, 8 scénarios x 1500 cycles)
- 3512 valeurs comparées (registres, mémoires, sorties) : **3504 identiques**. Les 8 écarts sont le registre d'heure
  (RF371) : 5 h côté CPython du banc (UTC) contre 6 h côté MicroPython (Europe/Paris) — attendu.
- Décision DT / état de K4 et « Cause DT » **identiques dans les 8 scénarios**.
- Vitesse : CPython 2,9 ms/scan ; MicroPython (PC) ≈ 7 ms/scan, dont ≈ 6 ms dans l'exécution des blocs.
  **Estimation non mesurée** pour l'ESP32-S3 : 30 à 60 fois plus lent qu'un PC, soit de l'ordre de 0,2 à 0,5 s par scan.
  D'où `scan_ms_default = 500` pour l'ESP32. Le scan de 100 ms du RPi n'est pas tenable tel quel.

## Pas de scan réel (nouveau)
En mode ESP32 le moteur mesure le pas réel entre deux scans (borné entre 0,5 x et 10 x le pas nominal) au lieu d'utiliser
le pas nominal : les temporisations restent exactes même si le scan ralentit (`engine.adaptive_dt = True`, activé par
`runtime.build`). Désactivé par défaut, donc les tests de parité ne changent pas.

## Test de bout en bout du HAL (faux `machine`, MicroPython unix)
Sondes simulées derrière 3 ADS1115 -> moteur transformé (scan 500 ms, 330 cycles) -> niveau de la broche de K4 :
SB1 = 20 °C -> relais relâché (niveau 1, chaudière autorisée) ; SB1 = 80 °C -> relais collé (niveau 0, bloquée) ;
poêle actif -> bloquée. Les 3 cas sont corrects, avec les températures lues à 20,0 / 80,0 °C. Le profil S3 envoie le
K4 du projet (BCM 13) sur le GPIO15 de l'ESP32. Ce test valide la logique du HAL, **pas** le comportement électrique
réel des broches (état au reset, niveaux, bruit), à vérifier au banc.

## Points de vigilance
- **Flottants** : les firmwares ESP32 usuels utilisent des flottants 32 bits (à vérifier sur le firmware retenu). Les
  accumulateurs (compteurs d'heures, énergie) perdent de la précision au-delà de ~16 millions d'unités : prévoir des
  entiers pour ces compteurs.
- **Pas de temps** : le moteur utilise un pas nominal (`scan_time_ms`). Sur ESP32 il faut le régler au pas réel
  (ou le mesurer à chaque scan), sinon les temporisations ralentissent.
- **Flash** : limiter la fréquence de sauvegarde de `backup_store.json`.
- Les tests ont été faits avec MicroPython 1.22 (PC). À rejouer sur le firmware réel (>= 1.27 pour le P4).

## Carte d'E/S (schéma `sortie_GPIO.sch`)
Relais : connecteur J7 (2x10), broches 1-2 = +5 V, 19-20 = GND, signaux 3 à 18, actifs bas.
K1..K8 = broches impaires (3,5,...,17), K9..K16 = broches paires (4,6,...,18) — identique à la table du moteur.

| K | J7 | GPIO RPi | K | J7 | GPIO RPi |
|---|----|----------|---|----|----------|
| 1 | 3 | 5 | 9 | 4 | 6 |
| 2 | 5 | 11 | 10 | 6 | 13 |
| 3 | 7 | 9 | 11 | 8 | 19 |
| 4 | 9 | 10 | 12 | 10 | 26 |
| 5 | 11 | 22 | 13 | 12 | 21 |
| 6 | 13 | 27 | 14 | 14 | 20 |
| 7 | 15 | 17 | 15 | 16 | 16 |
| 8 | 17 | 4 | 16 | 18 | 12 |

Entrées TOR 1 à 8 : GPIO 14, 15, 18, 23, 24, 25, 8, 7 (10 kΩ vers 3,3 V, contact sec vers GND).
I²C : SDA = GPIO2, SCL = GPIO3 ; 3 x ADS1115 (0x48, 0x49, 0x4A) ; 20 résistances 10 kΩ de diviseur.
Alimentation : +5 V commun entre l'embase RPi, J7 et la borne J20 ; le 3,3 V ne sert qu'aux pull-ups et aux ADS1115
(quelques mA) : le 3V3 d'une carte ESP32 suffit, les relais doivent être alimentés par J20.
Les projets désignent les broches par leur numéro BCM : le HAL ESP32 les convertira en GPIO ESP32 via le profil de
carte, **les projets existants n'ont donc pas à changer**.

ESP32-S3 : 26 signaux (16 + 8 + I²C) pour 25 GPIO libres avec PSRAM octale -> TOR8 sans GPIO direct (expandeur ou
module sans PSRAM octale). Le projet chauffage n'utilise que 4 relais et 2 entrées. Profil à valider au banc.

## Testé (sans matériel) / à valider sur carte
Testé sous MicroPython unix avec un faux `machine` : serveur REST (jeton, formats, fichiers + md5), déploiement
incrémental avec redémarrage et reprise du programme, dialogue Qt hors écran, ouverture d'un ancien projet, tests
existants du studio, parité moteur. **À valider au banc** : brochage ESP32-S3, comportement des broches au reset,
Wi-Fi/NTP (`netboot.py`), durée réelle du scan, firmware >= 1.27 (le P4 en particulier), profil P4.

## Correctif prog_h (2026-12-06)
Un bloc `prog_h` faisait planter MicroPython (segfault, MicroPython 1.22 unix) : la fonction interne `_in_range` capturait la
variable locale `now_min` du très gros `exec_block` (fermeture sur une variable locale). Correctif : `now_min` est un argument par
défaut (`def _in_range(..., now_min=now_min)`), comportement identique en CPython. Appliqué à `core/plc_engine.py` et à sa copie
`resources/plc_engine.py`. Les autres fermetures de `exec_block` ne capturent que des paramètres (`self`, `block`) et fonctionnent.
**Non vérifié sur carte réelle.**

## Parité mesurée (2026-12-06, MicroPython 1.22.1 unix)
89 types de blocs x 12 variantes x 6 cycles = 1068 cas, moteur CPython contre moteur transformé : 87 types identiques ;
`localtime` et `prog_h` ne diffèrent que par l'heure (fuseau UTC du banc contre Europe/Paris du shim). Test de bout en bout
(`Esp32Deployer` -> serveur sous MicroPython, faux `machine`) avec `prog_h`, `telegram_btn` et `localtime` : déploiement, idempotence,
mise à jour du runtime, jeton refusé : OK. Lancer par lots avec `micropython -X heapsize=64M` si le banc plante sur un gros jeu.

## Fonctions du RPi sur l'ESP32 (2026-12-08)
Implémentées dans `esp32/` (MicroPython asyncio, sans dépendance externe) et testées sous MicroPython unix :
- `netboot.py` : Ethernet filaire (`network.LAN`, RMII / W5500 SPI, constantes PHY et broches converties depuis le JSON), IP fixe
  (`ip,masque,passerelle,dns`), repli Wi-Fi, NTP, `status()` pour `/api/info`.
- `hal_esp32.py` : entrées impulsionnelles (`pulses` = `GPIO:RFxxx[:antirebond_ms]`, interruption sur front descendant, remise à
  zéro / préchargement par écriture du registre).
- `store_mp.py` : calibration, recettes, sauvegardes versionnées, historique en RAM (tampons circulaires).
- `web_mp.py` : pages SCADA / synoptique / accueil (`web/*.gz`), connexion par cookie (sel + SHA-256, verrouillage), historique,
  CSV, recettes, sauvegardes, calibration, rapports HTML/CSV/JSON, config Telegram, synoptique GET/POST. Les 39 routes `/api/...`
  appelées par les pages du RPi sont implémentées.
- `guest_mp.py` : page Invité (port web + 1), mêmes règles que `rpi_server/guest.py`.
- `tg_mp.py` : bot Telegram (alarmes, blocs TELEGRAM / TELEGRAM_BTN, commandes, rapport quotidien) en HTTPS asyncio.
- `mqtt_mp.py` : client MQTT 3.1.1 intégré, blocs `mqtt`, keepalive Venus, watchdog de valeur figée.
- `services_mp.py` : accroche historique / Telegram / MQTT sur `on_update` sans modifier le moteur.
- `server_mp.py` (0.2) : requêtes `GET /api/files/config.json` (jeton), envoi de fichiers par blocs, `web/<nom>` autorisés.
- `core/deployer_esp32.py` : pages web, synoptique, mot de passe haché avant envoi, fusion avec la config distante, mise à niveau
  d'un runtime 0.1, redémarrage seulement si le runtime change.
- `ui/esp32_deploy_dialog.py` : IP fixe, Ethernet, impulsions, interface web, services JSON.

Non implémenté : e-mails, DS18B20 (1-Wire), HTTPS, Socket.IO (les pages passent en interrogation), historique persistant.
Pièges MicroPython rencontrés : `next(it, defaut)` et `lambda` avec argument par défaut plantent ; fermeture sur une variable locale de
`exec_block` (segfault, voir ci-dessus).

## Reste à faire (validation sur carte)
Brochage S3, Wi-Fi / NTP, Ethernet réel (RMII, W5500), interruptions d'impulsions, TLS vers Telegram, mémoire avec pages + historique
+ TLS, durée du scan, profil P4. Tout a été testé uniquement avec faux `machine` / `network`, faux serveur Telegram et faux courtier.

## Rejouer les tests
Voir aussi `tests/esp32_parity/e2e_full.py` (carte complète, 58 contrôles) et `test_pulses_netboot.py`.
    python3 core/mpy_build.py core/plc_engine.py plc_engine_mp.py
    # test du HAL : copier aussi esp32/hal_esp32.py, esp32/runtime.py, tests/esp32_parity/fake_machine.py + test_hal.py,
    # resources/boards/esp32s3-carte-io.json (-> board.json) et project_io.json (gpio_config + analog_config du projet),
    # puis : micropython test_hal.py
    # puis, dans un dossier contenant plc_engine.py, plc_engine_mp.py, esp32/shims/*.py, compiled.json et drive.py :
    python3 drive.py 1500        # moteur d'origine  -> result_cpy.json
    micropython drive.py 1500    # moteur transformé -> result_mp.json
    python3 cmp.py               # compare les deux
