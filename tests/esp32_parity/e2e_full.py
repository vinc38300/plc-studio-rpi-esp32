"""Test de bout en bout du runtime ESP32 complet sous MicroPython (apt install micropython) : pages web, connexion, Telegram
(faux serveur API), MQTT (faux courtier), page Invité, historique, recettes, sauvegardes, calibration, rapports, redéploiement.
Usage : python3 tests/esp32_parity/e2e_full.py   (~90 s, ports 8099/8100/8191/18830)."""
import sys, json, os, shutil, time, subprocess, threading, asyncio, http.client, gzip, socket
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
from core import deployer_esp32 as D

PORT, GPORT, TGP, MQP = 8099, 8100, 8191, 18830
RESULTS = []
def check(name, cond, extra=''):
    RESULTS.append((name, bool(cond)))
    print(('  OK  ' if cond else '  KO  ') + name + (('  -> ' + str(extra)) if (extra and not cond) else ''))
def wait_for(fn, t=15, step=0.3):
    t0 = time.time()
    while time.time() - t0 < t:
        try:
            r = fn()
            if r: return r
        except Exception: pass
        time.sleep(step)
    return None

# ---------------- faux serveur Telegram ----------------
TG = {'updates': [], 'sent': [], 'calls': [], 'lock': threading.Lock()}
class TgH(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        n = int(self.headers.get('Content-Length', 0)); body = json.loads(self.rfile.read(n) or b'{}')
        method = self.path.split('/')[-1]
        with TG['lock']:
            TG['calls'].append((method, body))
            res = {'ok': True, 'result': True}
            if method == 'getUpdates':
                ups = TG['updates'][:]; TG['updates'].clear()
                res = {'ok': True, 'result': ups}
                if not ups: time.sleep(0.4)
            elif method in ('sendMessage', 'editMessageText'):
                TG['sent'].append((method, body))
        out = json.dumps(res).encode()
        self.send_response(200); self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(out))); self.end_headers(); self.wfile.write(out)
threading.Thread(target=lambda: ThreadingHTTPServer(('127.0.0.1', TGP), TgH).serve_forever(), daemon=True).start()
uid = [100]
def tg_say(text, chat=42):
    uid[0] += 1
    TG['updates'].append({'update_id': uid[0], 'message': {'message_id': uid[0], 'chat': {'id': chat}, 'text': text}})
def tg_cb(data, chat=42):
    uid[0] += 1
    TG['updates'].append({'update_id': uid[0], 'callback_query': {'id': 'cb%d' % uid[0], 'data': data, 'message': {'message_id': 7, 'chat': {'id': chat}, 'reply_markup': {'inline_keyboard': [[1], [2]]}}}})
def tg_texts(): return [b.get('text', '') for m, b in TG['sent']]

# ---------------- faux courtier MQTT ----------------
MQ = {'pubs': [], 'subs': [], 'writer': None, 'connects': 0}
async def mq_client(r, w):
    MQ['writer'] = w
    try:
        while True:
            h = await r.readexactly(1); n, m = 0, 1
            while True:
                c = (await r.readexactly(1))[0]; n += (c & 127) * m
                if not c & 128: break
                m *= 128
            body = await r.readexactly(n) if n else b''
            t = h[0] >> 4
            if t == 1: MQ['connects'] += 1; w.write(b'\x20\x02\x00\x00')
            elif t == 8:
                pid = body[:2]; l = (body[2] << 8) | body[3]; MQ['subs'].append(body[4:4 + l].decode()); w.write(b'\x90\x03' + pid + b'\x00')
            elif t == 3:
                l = (body[0] << 8) | body[1]; MQ['pubs'].append((body[2:2 + l].decode(), body[2 + l:].decode()))
            elif t == 12: w.write(b'\xd0\x00')
            await w.drain()
    except Exception: pass
def mq_inject(topic, payload):
    w = MQ['writer']; tb, pb = topic.encode(), payload.encode()
    pk = len(tb).to_bytes(2, 'big') + tb + pb
    loop.call_soon_threadsafe(lambda: (w.write(bytes([0x30, len(pk)]) + pk)))
loop = asyncio.new_event_loop()
def run_loop():
    asyncio.set_event_loop(loop)
    loop.run_until_complete(asyncio.start_server(mq_client, '127.0.0.1', MQP)); loop.run_forever()
threading.Thread(target=run_loop, daemon=True).start()

# ---------------- carte (MicroPython) ----------------
DEV = '/tmp/esp_dev_full'
shutil.rmtree(DEV, ignore_errors=True); shutil.rmtree('/tmp/srv_fs', ignore_errors=True); os.makedirs('/tmp/srv_fs')
cfg_ana = {}
prog = [
 {"id": "p1", "type": "prog_h", "name": "Planning", "sp_jour": 20.0, "sp_nuit": 17.0, "sp_vac": 15.0, "reg_sp": "RF5", "out_jour": "M6",
  "h_debut_j": 0, "m_debut_j": 0, "h_fin_j": 23, "m_fin_j": 59},
 {"id": "t1", "type": "telegram", "condition": "M1", "msg": "Défaut RF30={RF30:.1f}", "msg_clear": "Retour normal", "delay_s": 0, "repeat_s": 0},
 {"id": "b1", "type": "telegram_btn", "label": "Booster", "target": "M5", "cmd": "booster"},
 {"id": "m1", "type": "mqtt", "topic": "plc/test/sp", "reg_out": "RF30", "val_type": "float"},
 {"id": "m2", "type": "mqtt", "topic": "plc/test/out", "reg_in": "RF31", "retain": False},
]
synoptic = {"pages": [{"name": "Principal", "widgets": [{"type": "label", "text": "x"}]},
                      {"name": "🌐 Invités", "widgets": [{"type": "toggle", "varRef": "M5", "label": "Booster"},
                                                       {"type": "setpoint", "varRef": "RF40", "min": 10, "max": 25}]}], "images": []}
dev_cfg = {"token": "secret", "port": PORT, "hostname": "plc-test", "open_writes": False, "pulses": "40:RF500:5", "ip": "", "ethernet": "",
           "telegram": {"enabled": True, "token": "123:ABC", "chat_ids": ["42"], "api_base": "http://127.0.0.1:%d" % TGP, "report_enabled": False},
           "mqtt": {"enabled": True, "host": "127.0.0.1", "port": MQP, "keepalive": 60},
           "auth": {"enabled": True, "username": "admin", "password": "s3cret!"},
           "guest": {"enabled": True, "port": GPORT}, "history": {"points": 50, "period_s": 1}}
files = D.export_bundle(DEV, 'esp32s3-carte-io', {}, {}, dev_cfg, synoptic=synoptic)
print('bundle :', len(files), 'fichiers (dont %d pages web)' % sum(1 for f in files if f.startswith('web/')))
os.makedirs('/tmp/esp_test', exist_ok=True)
shutil.copy(os.path.join(ROOT, 'tests', 'esp32_parity', 'fake_machine.py'), '/tmp/esp_test/')
shutil.copy(os.path.join(ROOT, 'tests', 'esp32_parity', 'run_srv_test.py'), DEV + '/run_srv_test.py')
cfgj = json.load(open(DEV + '/config.json')); assert 's3cret!' not in json.dumps(cfgj) and 'password_sha256' in cfgj['auth']
sup = subprocess.Popen(['bash', '-c', 'cd %s && while true; do micropython -X heapsize=96M run_srv_test.py; sleep 0.5; done' % DEV], stdout=open('/tmp/esp_full.log', 'w'), stderr=subprocess.STDOUT, preexec_fn=os.setsid)
def req(method, path, body=None, port=PORT, headers=None, raw=False):
    c = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
    h = dict(headers or {})
    data = None
    if body is not None: data = json.dumps(body); h['Content-Type'] = 'application/json'
    c.request(method, path, data, h); r = c.getresponse(); b = r.read()
    hd = dict((k.lower(), v) for k, v in r.getheaders())
    if r.status == 200 and hd.get('content-encoding') == 'gzip': b = gzip.decompress(b)
    if raw: return r.status, b, hd
    try: return r.status, json.loads(b), hd
    except Exception: return r.status, b, hd
try:
    ok = wait_for(lambda: req('GET', '/api/info')[0] == 200, 25)
    check('carte démarrée (/api/info)', ok)
    info = req('GET', '/api/info')[1]
    check('info : version 0.2 + services', info['version'] == 'esp32-rt 0.2' and 'telegram' in info and 'mqtt' in info and info['auth'] is True, info)
    check('info : impulsions configurées', info.get('pulses') == {'RF500': 0}, info.get('pulses'))
    d = D.Esp32Deployer('127.0.0.1', PORT, 'secret', log_cb=lambda m: print('   ', m))
    r = d.deploy(prog, 'esp32s3-carte-io', {}, {}, {k: v for k, v in dev_cfg.items() if k not in ('auth',)} | {'auth': {'enabled': True, 'username': 'admin'}}, scan_ms=100, synoptic=synoptic)
    check('déploiement (jeton)', r.success, r.message)
    time.sleep(2)
    # --- authentification web
    s, b, h = req('GET', '/scada', raw=True)
    check('/scada sans connexion -> redirection /login', s == 302 and h.get('location') == '/login', (s, h))
    s, b, h = req('GET', '/login', raw=True); check('page /login', s == 200 and b'Connexion' in b)
    s, b, h = req('POST', '/api/login', {'username': 'admin', 'password': 'mauvais'}); check('login refusé', s == 401, (s, b))
    s, b, h = req('POST', '/api/login', {'username': 'admin', 'password': 's3cret!'}); check('login accepté + cookie', s == 200 and b.get('ok') and 'plcsid=' in h.get('set-cookie', ''), (s, b, h))
    ck = {'Cookie': h['set-cookie'].split(';')[0]}
    s, b, _ = req('GET', '/scada', headers=ck, raw=True); check('/scada avec session (HTML décompressé)', s == 200 and b'<html' in b.lower(), s)
    s, b, _ = req('GET', '/synoptic?mobile=1', headers=ck, raw=True); check('/synoptic?mobile=1 (force-mobile)', s == 200 and b'force-mobile' in b, s)
    s, b, _ = req('GET', '/static/synoptic_canvas.js', raw=True); check('/static/synoptic_canvas.js', s == 200 and len(b) > 100000, s)
    s, b, _ = req('POST', '/api/memory/write', {'ref': 'M1', 'value': True}); check('écriture sans session/jeton refusée (401)', s == 401, (s, b))
    s, b, _ = req('GET', '/api/state'); check('lecture /api/state libre (moniteur du studio)', s == 200 and b.get('running'), (s, str(b)[:80]))
    # --- écritures + Telegram bloc
    s, b, _ = req('POST', '/api/register/write', {'ref': 'RF30', 'value': 12.5}, headers=ck)
    s, b, _ = req('POST', '/api/memory/write', {'ref': 'M1', 'value': True}, headers=ck); check('écriture avec session', s == 200 and b.get('ok'), (s, b))
    check('Telegram : message du bloc TELEGRAM', wait_for(lambda: any('Défaut RF30=12.5' in t for t in tg_texts()), 15), tg_texts())
    req('POST', '/api/memory/write', {'ref': 'M1', 'value': False}, headers=ck)
    check('Telegram : message de retour à la normale', wait_for(lambda: any('Retour normal' in t for t in tg_texts()), 15), tg_texts())
    # --- Telegram commandes
    tg_say('/status'); check('Telegram : /status', wait_for(lambda: any('État PLC ESP32' in t for t in tg_texts()), 15), tg_texts())
    tg_say('/boutons'); check('Telegram : /boutons (clavier)', wait_for(lambda: any(b.get('reply_markup') and 'tgb:b1:on' in json.dumps(b['reply_markup']) for m, b in TG['sent']), 15))
    tg_cb('tgb:b1:on'); check('Telegram : bouton -> M5 actif', wait_for(lambda: req('GET', '/api/state')[1]['memory'].get('M5') is True, 15), req('GET', '/api/state')[1]['memory'])
    tg_say('/booster off'); check('Telegram : /booster off -> M5 inactif', wait_for(lambda: req('GET', '/api/state')[1]['memory'].get('M5') is False, 15))
    tg_say('/status', chat=99); check('Telegram : chat non autorisé refusé', wait_for(lambda: any('non autorisé' in t and '99' in t for t in tg_texts()), 15))
    tg_say('/consigne RF41 33'); wait_for(lambda: req('GET', '/api/state')[1]['registers'].get('RF41') == 33.0, 15)
    check('Telegram : /consigne RF41 33', req('GET', '/api/state')[1]['registers'].get('RF41') == 33.0)
    # --- MQTT
    check('MQTT : connecté + abonné', wait_for(lambda: 'plc/test/sp' in MQ['subs'], 15), MQ)
    mq_inject('plc/test/sp', '21.5'); check('MQTT : topic -> RF30', wait_for(lambda: req('GET', '/api/state')[1]['registers'].get('RF30') == 21.5, 10))
    req('POST', '/api/register/write', {'ref': 'RF31', 'value': 7}, headers=ck)
    check('MQTT : RF31 publié sur plc/test/out', wait_for(lambda: ('plc/test/out', '7.0') in MQ['pubs'], 10), MQ['pubs'][-4:])
    # --- page Invité
    s, b, _ = req('GET', '/', port=GPORT, raw=True); check('Invité : page /', s == 200 and b'pages-bar' in b, s)
    s, b, _ = req('GET', '/api/synoptic', port=GPORT); check('Invité : synoptique réduit à la page invité', s == 200 and len(b['pages']) == 1 and b['showNavBar'] is False, (s, str(b)[:100]))
    s, b, _ = req('POST', '/api/memory/write', {'ref': 'M5', 'value': True}, port=GPORT); check('Invité : commande autorisée (M5)', s == 200 and b.get('ok'), (s, b))
    s, b, _ = req('POST', '/api/memory/write', {'ref': 'M1', 'value': True}, port=GPORT); check('Invité : commande hors page refusée (403)', s == 403, (s, b))
    s, b, _ = req('POST', '/api/register/write', {'ref': 'RF40', 'value': 99}, port=GPORT); check('Invité : consigne bornée à 25', s == 200 and req('GET', '/api/state')[1]['registers'].get('RF40') == 25.0, (s, b))
    s, b, _ = req('POST', '/api/plc/stop', {}, port=GPORT); check('Invité : arrêt PLC impossible', s in (403, 404), s)
    s, b, _ = req('GET', '/api/state', port=GPORT); check('Invité : état filtré (seulement les variables de la page)', set(b['memory']) <= {'M5'} and 'RF40' in b['registers'] and 'RF30' not in b['registers'], str(b)[:200])
    # --- historique, recettes, sauvegardes, calibration, rapports
    time.sleep(3)
    s, b, _ = req('GET', '/api/analog/history?channel=ANA0&hours=1'); check('historique analogique (liste)', s == 200 and isinstance(b, list), (s, b))
    s, b, _ = req('GET', '/api/history/RF30?hours=1'); time.sleep(3)
    s, b, _ = req('GET', '/api/history/RF30?hours=1'); check('historique variable RF30 (suivie à la demande)', s == 200 and len(b) >= 1 and 'ts' in b[0], (s, b))
    s, b, _ = req('GET', '/api/history/RF30/csv?hours=1', raw=True); check('historique CSV', s == 200 and b.startswith(b'timestamp,datetime,ref,value'), (s, b[:60]))
    s, b, _ = req('POST', '/api/recipes/save', {'name': 'hiver', 'description': 'd', 'setpoints': {'RF5': 21}}, headers=ck); check('recette : enregistrer', b.get('ok'))
    s, b, _ = req('GET', '/api/recipes'); check('recette : lister', 'hiver' in b, b)
    s, b, _ = req('POST', '/api/recipes/apply', {'name': 'hiver'}, headers=ck); check('recette : appliquer', b.get('ok') and req('GET', '/api/state')[1]['registers'].get('RF5') in (21.0, 20.0), b)
    s, b, _ = req('POST', '/api/backup/save', {'label': 'test'}, headers=ck); check('sauvegarde : créer', b.get('ok'), b)
    s, b, _ = req('GET', '/api/backup/list'); bid = b[0]['id'] if b else None; check('sauvegarde : lister (auto-déploiement + manuelle)', len(b) >= 2, b)
    s, b, _ = req('POST', '/api/backup/restore', {'id': bid}, headers=ck); check('sauvegarde : restaurer', b.get('ok') and b.get('blocks') == len(prog), b)
    s, b, _ = req('GET', '/api/backup/download/' + bid, headers=ck, raw=True); check('sauvegarde : télécharger', s == 200 and b'"program"' in b, s)
    s, b, _ = req('POST', '/api/calibration/ANA0', {'name': 'Départ', 'offset': 1.5}, headers=ck); check('calibration : écrire', b.get('ok'))
    s, b, _ = req('GET', '/api/calibration'); check('calibration : lire', b['ANA0']['name'] == 'Départ' and b['ANA0']['offset'] == 1.5, b.get('ANA0'))
    s, b, _ = req('GET', '/api/report/html?hours=1', raw=True); check('rapport HTML', s == 200 and b'Rapport PLC ESP32' in b, s)
    s, b, _ = req('GET', '/api/report/csv?hours=1', raw=True); check('rapport CSV', s == 200 and b.startswith(b'timestamp'), s)
    s, b, _ = req('GET', '/api/report/json?hours=1'); check('rapport JSON', s == 200 and isinstance(b, dict))
    s, b, _ = req('POST', '/api/synoptic', synoptic, headers=ck); check('synoptique : enregistrer depuis l\'éditeur web', b.get('ok'), (s, b))
    s, b, _ = req('GET', '/api/synoptic', headers=ck); check('synoptique : relire', len(b['pages']) == 2, str(b)[:80])
    s, b, _ = req('GET', '/api/telegram/config'); check('Telegram : config (jeton masqué)', b.get('has_token') and 'token' not in b and b.get('bot_running'), b)
    s, b, _ = req('POST', '/api/telegram/test', {}, headers=ck); check('Telegram : /api/telegram/test', b.get('ok'), b)
    # --- configuration à chaud + conservation au redéploiement
    s, b, _ = req('POST', '/api/telegram/config', {'alarm_high': 77, 'report_hour': 9}, headers=ck); check('Telegram : modifier la config à chaud', b.get('ok'))
    r = d.deploy(prog, 'esp32s3-carte-io', {}, {}, {'token': 'secret', 'port': PORT, 'hostname': 'plc-test', 'open_writes': False, 'pulses': '40:RF500:5', 'ip': '', 'ethernet': ''}, scan_ms=100, synoptic=synoptic)
    check('redéploiement sans services : config fusionnée', r.success, r.message)
    rc = d.remote_config()
    check('config distante conservée (telegram 77 / mqtt / auth)', rc and rc['telegram']['alarm_high'] == 77 and rc['mqtt']['host'] == '127.0.0.1' and rc['auth']['password_sha256'], rc)
    s, b, h = req('POST', '/api/login', {'username': 'admin', 'password': 's3cret!'}); ck = {'Cookie': h['set-cookie'].split(';')[0]}   # la carte a redémarré : session perdue
    s, b, _ = req('POST', '/api/auth/config', {'username': 'admin', 'password': 'nouveau'}, headers=ck); check('connexion : changer le mot de passe', b.get('ok'), b)
    s, b, _ = req('POST', '/api/login', {'username': 'admin', 'password': 'nouveau'}); check('connexion avec le nouveau mot de passe', s == 200 and b.get('ok'), (s, b))
    s, b, _ = req('GET', '/api/files/config.json'); check('GET /api/files sans jeton refusé', s == 401, s)
    for i in range(6): req('POST', '/api/login', {'username': 'admin', 'password': 'x'})
    s, b, _ = req('POST', '/api/login', {'username': 'admin', 'password': 'nouveau'}); check('verrouillage après 5 échecs (429)', s == 429, s)
finally:
    os.killpg(os.getpgid(sup.pid), 15)
bad = [n for n, ok in RESULTS if not ok]
print('\nRÉSULTAT : %d/%d OK' % (len(RESULTS) - len(bad), len(RESULTS)), '| KO :', bad)
print(open('/tmp/esp_full.log').read()[-1500:])
