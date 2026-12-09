# Test hors écran du dialogue de déploiement ESP32 contre un runtime MicroPython réel.
import sys, os, json, shutil, time, subprocess
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
sys.path.insert(0, '/home/claude/w/stage')
from PyQt5.QtWidgets import QApplication
from PyQt5.QtCore import QTimer, QEventLoop
from core import deployer_esp32 as D, boards
from core.project import Project
from ui.esp32_deploy_dialog import Esp32DeployDialog

# 1) ancien projet : chargé avec les défauts rpi / esp32
p = Project.load('/home/claude/w/v514.plcproj')
print('projet v5_14 : target=%s esp32=%s' % (p.target, p.esp32))

DEV = '/tmp/esp_dev'
shutil.rmtree(DEV, ignore_errors=True)
prog = json.load(open('/tmp/compiled_prog.json'))
io = json.load(open('/home/claude/w/mp/haltest/project_io.json'))
D.export_bundle(DEV, 'esp32s3-carte-io', io['gpio_config'], io['analog_config'], {"token": "secret", "port": 8099})
os.makedirs('/tmp/esp_test', exist_ok=True)
shutil.copy('/home/claude/w/stage/tests/esp32_parity/fake_machine.py', '/tmp/esp_test/')
shutil.copy('/home/claude/w/stage/tests/esp32_parity/run_srv_test.py', DEV + '/run_srv_test.py')
shutil.rmtree('/tmp/srv_fs', ignore_errors=True); os.makedirs('/tmp/srv_fs')
sup = subprocess.Popen(['bash', '-c', 'cd %s && while true; do micropython run_srv_test.py; sleep 0.5; done' % DEV],
                       stdout=open('/tmp/esp_sup.log', 'w'), stderr=subprocess.STDOUT, preexec_fn=os.setsid)
try:
    app = QApplication([])
    dlg = Esp32DeployDialog(p.esp32, prog, io['gpio_config'], io['analog_config'])
    print('cartes proposées :', [dlg.cb_board.itemData(i) for i in range(dlg.cb_board.count())])
    dlg.ed_host.setText('127.0.0.1'); dlg.sp_port.setValue(8099); dlg.ed_token.setText('secret'); dlg.sp_scan.setValue(500)
    ok_signal = []
    dlg.deploy_done.connect(ok_signal.append)
    def wait(pred, secs=40):
        loop = QEventLoop(); t = QTimer(); t.setInterval(200)
        t0 = time.time()
        def tick():
            if pred() or time.time() - t0 > secs: loop.quit()
        t.timeout.connect(tick); t.start(); loop.exec_(); t.stop()
    t0 = time.time()
    while time.time() - t0 < 15 and not D.Esp32Deployer('127.0.0.1', 8099, 'secret').ping():
        time.sleep(1)
    dlg._test(); wait(lambda: dlg.bt_test.isEnabled() and 'ESP32' not in '' and 'esp32' in dlg.log.toPlainText().lower())
    dlg._deploy(); wait(lambda: bool(ok_signal) and dlg.bt_deploy.isEnabled())
    print('--- journal du dialogue ---'); print(dlg.log.toPlainText())
    print('deploy_done émis :', ok_signal, '| jeton mémorisé dans le projet :', 'token' in dlg.esp32_config)
    print('config projet mise à jour :', {k: v for k, v in dlg.esp32_config.items()})
    # jeton manquant
    dlg.ed_token.setText(''); dlg.log.clear(); dlg._deploy()
    print('sans jeton :', dlg.log.toPlainText().strip())
finally:
    os.killpg(os.getpgid(sup.pid), 15)
