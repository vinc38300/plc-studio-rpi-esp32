# Test du déployeur ESP32 du studio contre un runtime MicroPython réel (sous MicroPython unix).
import sys, json, os, shutil, time, subprocess
sys.path.insert(0, '/home/claude/w/stage')
from core import deployer_esp32 as D

DEV = '/tmp/esp_dev'
shutil.rmtree(DEV, ignore_errors=True)
prog = json.load(open('/tmp/compiled_prog.json'))
io = json.load(open('/home/claude/w/mp/haltest/project_io.json'))
dev_cfg = {"token": "secret", "port": 8099}

files = D.export_bundle(DEV, 'esp32s3-carte-io', io['gpio_config'], io['analog_config'], dev_cfg)
print('bundle exporté :', len(files), 'fichiers ->', files)
os.makedirs('/tmp/esp_test', exist_ok=True)
shutil.copy('/home/claude/w/stage/tests/esp32_parity/fake_machine.py', '/tmp/esp_test/')
shutil.copy('/home/claude/w/stage/tests/esp32_parity/run_srv_test.py', DEV + '/run_srv_test.py')
shutil.rmtree('/tmp/srv_fs', ignore_errors=True); os.makedirs('/tmp/srv_fs')
sup = subprocess.Popen(['bash', '-c', 'cd %s && while true; do micropython run_srv_test.py; sleep 0.5; done' % DEV],
                       stdout=open('/tmp/esp_sup.log', 'w'), stderr=subprocess.STDOUT, preexec_fn=os.setsid)
try:
    d = D.Esp32Deployer('127.0.0.1', 8099, 'secret', log_cb=lambda m: print('  ', m))
    t0 = time.time()
    while time.time() - t0 < 15 and not d.ping():
        time.sleep(1)
    print('ping            :', d.ping().message)
    r = d.deploy(prog, 'esp32s3-carte-io', io['gpio_config'], io['analog_config'], dev_cfg, scan_ms=100)
    print('deploy #1       :', r.success, r.message)
    time.sleep(4)
    st = d._req('GET', '/api/state')[1]
    print('état            : running=%s cycle=%s causeDT=%s K4=%s' % (st['running'], st['cycle'], st['registers'].get('RF375'), st['gpio']['13']['value']))
    # runtime déjà à jour -> aucun fichier renvoyé
    r = d.deploy(prog, 'esp32s3-carte-io', io['gpio_config'], io['analog_config'], dev_cfg)
    print('deploy #2 (idem):', r.success, r.message)
    # simuler un runtime obsolète sur la carte -> mise à jour + redémarrage + reprise
    open(DEV + '/netboot.py', 'w').write('# obsolète\n')
    r = d.deploy(prog, 'esp32s3-carte-io', io['gpio_config'], io['analog_config'], dev_cfg, scan_ms=100)
    print('deploy #3 (maj) :', r.success, r.message)
    time.sleep(4)
    st = d._req('GET', '/api/state')[1]
    print('état après maj  : running=%s cycle=%s causeDT=%s' % (st['running'], st['cycle'], st['registers'].get('RF375')))
    print('netboot.py restauré :', open(DEV + '/netboot.py').read()[:30].strip())
    bad = D.Esp32Deployer('127.0.0.1', 8099, 'mauvais', log_cb=print).deploy(prog, 'esp32s3-carte-io', {}, {}, {})
    print('mauvais jeton   :', bad.success, '|', bad.message[:80])
finally:
    os.killpg(os.getpgid(sup.pid), 15)
