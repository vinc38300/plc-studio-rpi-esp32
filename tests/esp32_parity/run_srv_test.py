# Lance le runtime ESP32 complet sous MicroPython unix avec un faux `machine` (répertoire courant = « flash » de la carte).
import sys
sys.path.insert(0, '.')
sys.path.insert(1, '/tmp/esp_test')
import fake_machine
sys.modules['machine'] = fake_machine
import plc_engine_mp
plc_engine_mp._BASE = '/tmp/srv_fs/'
import runtime
runtime.main()
