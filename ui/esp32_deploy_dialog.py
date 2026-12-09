"""ui/esp32_deploy_dialog.py — Déploiement vers une carte ESP32 (S3 / P4).

Dialogue indépendant du déploiement RPi (ui/deploy_dialog.py n'est pas modifié).
"""
import json
import threading

from PyQt5.QtCore import QObject, pyqtSignal, Qt
from PyQt5.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QLabel, QLineEdit, QSpinBox,
                             QComboBox, QPushButton, QTextEdit, QCheckBox, QFileDialog, QMessageBox)

from core import boards, deployer_esp32 as D


class _Sig(QObject):
    log = pyqtSignal(str)
    done = pyqtSignal(bool, str)


class Esp32DeployDialog(QDialog):
    deploy_done = pyqtSignal(bool)

    def __init__(self, esp32_cfg: dict, program: list, gpio_config: dict, analog_config: dict, parent=None,
                 synoptic: dict = None):
        super().__init__(parent)
        self.setWindowTitle("Déployer vers ESP32")
        self.setMinimumWidth(560)
        self.esp32_config = dict(esp32_cfg or {})
        self.program = program
        self.gpio_config = gpio_config or {}
        self.analog_config = analog_config or {}
        self.synoptic = synoptic or None
        self._sig = _Sig()
        self._sig.log.connect(self._append)
        self._sig.done.connect(self._on_done)
        self._build()

    # ── UI ───────────────────────────────────────────────────────────────────
    def _build(self):
        c = self.esp32_config
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("<b>Carte ESP32 (runtime MicroPython du studio)</b>"))
        form = QFormLayout()
        self.ed_host = QLineEdit(c.get("host", ""))
        self.ed_host.setPlaceholderText("192.168.1.60 ou plc-esp32.local")
        form.addRow("IP / hôte :", self.ed_host)
        self.sp_port = QSpinBox(); self.sp_port.setRange(1, 65535); self.sp_port.setValue(int(c.get("port", 80)))
        form.addRow("Port :", self.sp_port)
        self.ed_token = QLineEdit(c.get("token", ""))
        self.ed_token.setEchoMode(QLineEdit.Password)
        self.ed_token.setPlaceholderText("jeton d'accès (obligatoire pour déployer)")
        form.addRow("Jeton :", self.ed_token)
        self.cb_board = QComboBox()
        for b in boards.list_boards("esp32"):
            self.cb_board.addItem(b["label"], b["id"])
        i = self.cb_board.findData(c.get("board", "esp32s3-carte-io"))
        if i >= 0:
            self.cb_board.setCurrentIndex(i)
        form.addRow("Carte / profil :", self.cb_board)
        self.sp_scan = QSpinBox(); self.sp_scan.setRange(100, 5000); self.sp_scan.setSingleStep(100)
        self.sp_scan.setSuffix(" ms"); self.sp_scan.setValue(int(c.get("scan_ms", 500)))
        form.addRow("Pas de scan :", self.sp_scan)
        self.ed_ssid = QLineEdit(c.get("wifi_ssid", ""))
        form.addRow("Wi-Fi (SSID) :", self.ed_ssid)
        self.ed_wpwd = QLineEdit(); self.ed_wpwd.setEchoMode(QLineEdit.Password)
        self.ed_wpwd.setPlaceholderText("mot de passe Wi-Fi (non mémorisé)")
        form.addRow("Wi-Fi (mot de passe) :", self.ed_wpwd)
        self.ed_name = QLineEdit(c.get("hostname", "plc-esp32"))
        form.addRow("Nom d'hôte :", self.ed_name)
        self.ed_ip = QLineEdit(c.get("ip", ""))
        self.ed_ip.setPlaceholderText("vide = DHCP — ou : 192.168.1.60,255.255.255.0,192.168.1.1,192.168.1.1")
        form.addRow("IP fixe :", self.ed_ip)
        self.ed_eth = QLineEdit(c.get("ethernet", ""))
        self.ed_eth.setPlaceholderText('Ethernet (JSON network.LAN) — ex. {"phy_type":"PHY_IP101","phy_addr":1,"mdc":31,"mdio":52,"power":51}')
        form.addRow("Ethernet :", self.ed_eth)
        self.ed_pulses = QLineEdit(c.get("pulses", ""))
        self.ed_pulses.setPlaceholderText("Impulsions : GPIO:RFxxx[:antirebond_ms], …  ex. 14:RF500:5")
        form.addRow("Entrées impulsionnelles :", self.ed_pulses)
        lay.addLayout(form)
        self.ck_web = QCheckBox("Interface web de la carte : SCADA, synoptique, page Invité, historique, recettes, sauvegardes, rapports")
        self.ck_web.setChecked(bool(c.get("web", True)))
        lay.addWidget(self.ck_web)
        lay.addWidget(QLabel("Services (JSON facultatif) — Telegram, MQTT, connexion web ; mot de passe en clair converti en empreinte :"))
        self.ed_services = QTextEdit(); self.ed_services.setMaximumHeight(90)
        self.ed_services.setPlaceholderText('{"telegram": {"enabled": true, "token": "123:ABC", "chat_ids": ["12345"]},\n'
                                            ' "mqtt": {"enabled": true, "host": "192.168.1.10"},\n'
                                            ' "auth": {"enabled": true, "username": "admin", "password": "…"}}')
        self.ed_services.setPlainText(c.get("services", ""))
        lay.addWidget(self.ed_services)
        self.ck_runtime = QCheckBox("Mettre à jour le runtime de la carte si nécessaire (fichiers modifiés uniquement)")
        self.ck_runtime.setChecked(True)
        lay.addWidget(self.ck_runtime)
        self.ck_open = QCheckBox("Autoriser les écritures opérateur (synoptique) sans jeton — le déploiement reste protégé")
        self.ck_open.setChecked(bool(c.get("open_writes", False)))
        lay.addWidget(self.ck_open)
        self.ck_save_token = QCheckBox("Mémoriser le jeton dans le projet (texte clair dans le fichier .plcproj)")
        self.ck_save_token.setChecked(False)
        lay.addWidget(self.ck_save_token)
        note = QLabel("ℹ️ La carte héberge les pages web du RPi (http://<carte>/scada, /synoptic ; page Invité sur le port + 1). "
                      "Les réglages Telegram / MQTT / connexion faits depuis ces pages sont conservés au redéploiement.\n"
                      "Carte neuve : « Exporter le runtime… » puis copie USB (voir le message affiché).")
        note.setStyleSheet("color:#8b949e; font-size:11px;"); note.setWordWrap(True)
        lay.addWidget(note)
        row = QHBoxLayout()
        self.bt_test = QPushButton("Tester la carte")
        self.bt_deploy = QPushButton("🚀 Déployer"); self.bt_deploy.setDefault(True)
        self.bt_export = QPushButton("Exporter le runtime…")
        self.bt_close = QPushButton("Fermer")
        for b in (self.bt_test, self.bt_export, self.bt_deploy, self.bt_close):
            row.addWidget(b)
        lay.addLayout(row)
        self.log = QTextEdit(); self.log.setReadOnly(True); self.log.setMinimumHeight(160)
        lay.addWidget(self.log)
        self.bt_test.clicked.connect(self._test)
        self.bt_deploy.clicked.connect(self._deploy)
        self.bt_export.clicked.connect(self._export)
        self.bt_close.clicked.connect(self.accept)

    # ── outils ───────────────────────────────────────────────────────────────
    def _append(self, m):
        self.log.append(m)

    def _device_config(self) -> dict:
        cfg = {"token": self.ed_token.text(), "port": self.sp_port.value(), "hostname": self.ed_name.text().strip() or "plc-esp32",
               "open_writes": self.ck_open.isChecked()}
        if self.ed_ssid.text().strip():
            cfg["wifi"] = {"ssid": self.ed_ssid.text().strip(), "password": self.ed_wpwd.text()}
        cfg["ip"] = self.ed_ip.text().strip()
        cfg["ethernet"] = self.ed_eth.text().strip()
        cfg["pulses"] = self.ed_pulses.text().strip()
        txt = self.ed_services.toPlainText().strip()
        if txt:
            svc = json.loads(txt)                      # JSON invalide : ValueError, signalé par l'appelant
            if not isinstance(svc, dict):
                raise ValueError("les services doivent former un objet JSON")
            cfg.update(svc)
        return cfg

    def _deployer(self):
        return D.Esp32Deployer(self.ed_host.text().strip(), self.sp_port.value(), self.ed_token.text(),
                               log_cb=self._sig.log.emit)

    def _busy(self, b):
        for w in (self.bt_test, self.bt_deploy, self.bt_export):
            w.setEnabled(not b)

    def _run(self, fn):
        self._busy(True)
        def work():
            try:
                ok, msg = fn()
            except Exception as e:
                ok, msg = False, str(e)
            self._sig.done.emit(bool(ok), msg)
        threading.Thread(target=work, daemon=True).start()

    def _on_done(self, ok, msg):
        self._busy(False)
        self._append(("✓ " if ok else "✗ ") + msg)

    # ── actions ──────────────────────────────────────────────────────────────
    def _test(self):
        if not self.ed_host.text().strip():
            self._append("✗ Renseignez l'adresse de la carte"); return
        def f():
            r = self._deployer().ping()
            return r.success, r.message
        self._run(f)

    def _deploy(self):
        if not self.ed_host.text().strip():
            self._append("✗ Renseignez l'adresse de la carte"); return
        if not self.ed_token.text():
            self._append("✗ Le jeton est obligatoire pour déployer"); return
        board = self.cb_board.currentData()
        try:
            dev = self._device_config()
        except ValueError as e:
            self._append("✗ Services : JSON invalide (%s)" % e); return
        scan, upd, web = self.sp_scan.value(), self.ck_runtime.isChecked(), self.ck_web.isChecked()
        def f():
            r = self._deployer().deploy(self.program, board, self.gpio_config, self.analog_config, dev,
                                        scan_ms=scan, update_runtime=upd, synoptic=self.synoptic, web=web)
            if r.success:
                self.esp32_config.update({"host": self.ed_host.text().strip(), "port": self.sp_port.value(), "board": board,
                                          "scan_ms": scan, "hostname": dev["hostname"], "wifi_ssid": self.ed_ssid.text().strip(),
                                          "open_writes": dev["open_writes"], "ip": dev["ip"], "ethernet": dev["ethernet"],
                                          "pulses": dev["pulses"], "web": web})
                if self.ck_save_token.isChecked():
                    self.esp32_config["token"] = self.ed_token.text()
                    self.esp32_config["services"] = self.ed_services.toPlainText().strip()
                else:
                    self.esp32_config.pop("token", None)
                    self.esp32_config.pop("services", None)
            self.deploy_done.emit(r.success)
            return r.success, r.message
        self._run(f)

    def _export(self):
        d = QFileDialog.getExistingDirectory(self, "Dossier de destination du runtime ESP32")
        if not d:
            return
        try:
            files = D.export_bundle(d, self.cb_board.currentData(), self.gpio_config, self.analog_config, self._device_config(),
                                    synoptic=self.synoptic, web=self.ck_web.isChecked())
        except Exception as e:
            self._append("✗ export : %s" % e); return
        self._append("✓ %d fichiers écrits dans %s" % (len(files), d))
        QMessageBox.information(self, "Premier flash USB",
            "1. Flasher le firmware MicroPython (≥ 1.27 pour l'ESP32-P4) : https://micropython.org/download/\n"
            "2. Copier le runtime sur la carte :\n    mpremote connect auto cp -r %s/. :\n"
            "3. Redémarrer :\n    mpremote connect auto reset\n\n"
            "La carte se connecte alors au Wi-Fi configuré ; le bouton « Déployer » prend ensuite le relais par le réseau." % d)
