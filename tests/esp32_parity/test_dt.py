import sys, time
sys.path.insert(0,'.')
import fake_machine; sys.modules['machine']=fake_machine
import plc_engine_mp as pe
e=pe.PLCEngine(); e.scan_time_ms=100
print('adaptive off ->', pe._mp_dt(e))
e.adaptive_dt=True
pe._mp_dt(e)                       # initialise
time.sleep(0.30); print('adaptive on, ~300 ms réels ->', round(pe._mp_dt(e)))
time.sleep(0.01); print('trop court, borné à 0,5*nominal ->', round(pe._mp_dt(e)))
