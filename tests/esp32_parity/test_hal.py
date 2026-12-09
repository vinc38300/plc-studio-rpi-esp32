# Test de bout en bout du HAL ESP32 : sondes simulées (ADS1115) -> moteur transformé -> niveaux de broches.
# À lancer avec MicroPython dans un dossier contenant plc_engine_mp.py, hal_esp32.py, runtime.py, shims, compiled.json,
# board.json (profil esp32s3-carte-io), project_io.json (gpio_config + analog_config du projet).
import sys, json
sys.path.insert(0, '.')
import fake_machine
sys.modules['machine'] = fake_machine
import plc_engine_mp as pe
import time as _rt
class FT:
    def __getattr__(self, k): return getattr(_rt, k)
    def sleep(self, s): pass
pe.time = FT()
pe._BASE = '/tmp/hal_fs/'
import runtime

profile = json.load(open('board.json'))
prog = json.load(open('compiled.json'))
io = json.load(open('project_io.json'))
l2p = profile['logical_to_physical']
K4_ESP = [v['esp_gpio'] for v in l2p['relay_k'].values() if v['logical'] == 13][0]
CR1_ESP = [v['esp_gpio'] for v in l2p['relay_k'].values() if v['logical'] == 5][0]

def ana(i): return (0x48 + i // 4, i % 4)

def scenario(name, temps, expect_k4, cycles=330):
    fake_machine.Pin.registry.clear()
    fake_machine.I2C.temps = {ana(i): t for i, t in temps.items()}
    e, hal = runtime.build(pe, profile, json.loads(json.dumps(prog)), io['gpio_config'], io['analog_config'], scan_ms=500, adaptive_dt=False)
    for n in ('_read_hardware_analogs',):
        pass
    cnt = [0]
    base = e.on_update
    def upd(snap):
        base(snap)
        cnt[0] += 1
        if cnt[0] >= cycles: e._running = False
    e.on_update = upd
    e._running = True
    e._scan_loop()
    k4 = fake_machine.Pin.registry[K4_ESP].value()
    ok = (k4 == expect_k4)
    print(('OK  ' if ok else 'ECHEC'), name, '| K4 GPIO%d niveau=%d (attendu %d)' % (K4_ESP, k4, expect_k4),
          '| cause DT=%s' % int(e.registers.get('RF375', -1)), '| SB1=%.1f°C' % e.read_analog('RF115'),
          '| wdt feeds=%d' % (hal.wdt.feeds if hal.wdt else 0), '| non mappées=%s' % hal.unmapped)
    return ok

# relais actifs bas : niveau 1 = relais relâché = contact NF fermé = chaudière autorisée
res = [
 scenario('SB1=20 (ballon froid)  -> autorisée', {0: 20, 1: 20, 2: 20, 4: 10, 5: 12, 6: 20, 7: 20}, 1),
 scenario('SB1=80 (ballon chaud)  -> bloquée',   {0: 20, 1: 80, 2: 20, 4: 10, 5: 12, 6: 20, 7: 20}, 0),
 scenario('poêle SD1=60           -> bloquée',   {0: 60, 1: 20, 2: 20, 4: 10, 5: 12, 6: 20, 7: 20}, 0),
]
print('RESULTAT', 'TOUT OK' if all(res) else 'ECHEC')
