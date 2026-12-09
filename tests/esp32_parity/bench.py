import sys, json, os
sys.path.insert(0,'.')
IS_MP = sys.implementation.name == 'micropython'
if IS_MP:
    import plc_engine_mp as pe
    import time as _rt
    class FT:
        def __getattr__(self,k): return getattr(_rt,k)
        def sleep(self,s): pass
    pe.time=FT(); pe._BASE='/tmp/bn_mp/'
    now=lambda: _rt.ticks_ms()/1000.0
else:
    import plc_engine as pe, time
    time.sleep=lambda s:None
    now=time.time
prog=json.load(open('compiled.json'))
e=pe.PLCEngine(); e.scan_time_ms=100
d='/tmp/bn_%s'%('mp' if IS_MP else 'cpy')
try: os.mkdir(d)
except OSError: pass
e._backup_store_path=lambda: d+'/b.json'
e.load_program(json.loads(json.dumps(prog)))
for n in ('_init_hardware','_read_hardware_analogs','_watchdog_open','_watchdog_kick','_watchdog_close'): setattr(e,n,lambda *a: None)
for k,v in {'ANA0':20.0,'ANA1':20.0,'ANA5':12.0,'ANA4':10.0,'ANA2':20.0,'ANA6':20.0,'ANA7':20.0}.items(): e.set_analog_celsius(k,v)
N=2000; c=[0]
def upd(s):
    c[0]+=1
    if c[0]>=N: e._running=False
e.on_update=upd; e._running=True
t0=now(); e._scan_loop(); dt=now()-t0
print(('MicroPython' if IS_MP else 'CPython'),'%.2f ms/cycle'%(dt/N*1000))
