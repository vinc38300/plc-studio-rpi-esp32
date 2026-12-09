# Pilote de parité : s'exécute à l'identique sous CPython (moteur original) et MicroPython (moteur transformé)
import sys, json, os
_n = [0]
IS_MP = sys.implementation.name == 'micropython'
sys.path.insert(0, '.')
if IS_MP:
    import plc_engine_mp as pe
    import time as _real_time
    class FakeTime:
        def __getattr__(self, k): return getattr(_real_time, k)
        def sleep(self, s): pass
    pe.time = FakeTime()
else:
    import plc_engine as pe
    import time as _real_time
    _real_time.sleep = lambda s: None

prog = json.load(open('compiled.json'))
BASE = {'ANA0': 20.0, 'ANA1': 20.0, 'ANA5': 12.0, 'ANA4': 10.0, 'ANA2': 20.0, 'ANA6': 20.0, 'ANA7': 20.0}
SCEN = [
 ('normal SB1=20', {}, {}, {}),
 ('SB1=80', {'ANA1': 80.0}, {}, {}),
 ('hors-gel bouton', {}, {'Bouton_R/N': True}, {}),
 ('hors-gel + gel SA1=3', {'ANA5': 3.0}, {'Bouton_R/N': True}, {}),
 ('mode 2', {}, {}, {'Mode chauffage': 2}),
 ('poele SD1=60', {'ANA0': 60.0}, {}, {}),
 ('ECS seule SB1=20', {}, {'Chauffage coupé ECS seule': True}, {}),
 ('ECS seule SB1=70', {'ANA1': 70.0}, {'Chauffage coupé ECS seule': True}, {}),
]
CYCLES = int(sys.argv[1]) if len(sys.argv) > 1 else 1500

def run(temps, dv, av):
    p = json.loads(json.dumps(prog))
    for b in p:
        if b.get('type') == 'av':
            vn = b.get('varname') or b.get('name')
            if vn in av: b['default'] = av[vn]
    e = pe.PLCEngine()
    e.scan_time_ms = 100
    _n[0] += 1
    d = '/tmp/par_%s_%d' % ('mp' if IS_MP else 'cpy', _n[0])
    try:
        os.mkdir(d)
    except OSError:
        pass
    e._backup_store_path = lambda: d + '/backup_store.json'
    e.load_program(p)
    e._init_hardware = lambda: None
    e._read_hardware_analogs = lambda: None
    e._watchdog_open = lambda: None
    e._watchdog_kick = lambda: None
    e._watchdog_close = lambda: None
    tt = dict(BASE); tt.update(temps)
    for k, v in tt.items(): e.set_analog_celsius(k, v)
    for k, v in dv.items():
        e.dv_vars[k] = v; e.dv_vars[k.lower()] = v
    cnt = [0]
    def upd(snap):
        cnt[0] += 1
        if cnt[0] >= CYCLES: e._running = False
    e.on_update = upd
    e._running = True
    e.cycle_count = 0
    e._scan_loop()
    regs = {k: round(float(v), 3) for k, v in e.registers.items()}
    gp = {str(k): int(bool(v['value'])) for k, v in e.gpio.items() if v.get('mode') == 'output'}
    mem = {k: int(bool(v)) for k, v in e.memory.items()}
    return {'regs': regs, 'gpio': gp, 'mem': mem}

out = {}
for name, t, d, a in SCEN:
    out[name] = run(t, d, a)
json.dump(out, open('result_mp.json' if IS_MP else 'result_cpy.json', 'w'))
print('done', 'MP' if IS_MP else 'CPython', len(out))
