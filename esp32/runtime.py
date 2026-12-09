"""Point d'entrée MicroPython (copié en main.py par le déploiement).

Fichiers attendus sur la carte : plc_engine_mp.py (moteur transformé), hal_esp32.py, board.json (profil),
program.json (programme compilé), gpio_config.json / analog_config.json (extraits du projet, facultatifs),
config.json (réseau, jeton, services), shims (threading, typing, logging, traceback, datetime, statistics),
store_mp / web_mp / guest_mp / tg_mp / mqtt_mp / services_mp, web/*.gz (pages), synoptic.json.
"""
import json


def load_json(path, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def build(engine_module, profile, program, gpio_cfg=None, analog_cfg=None, scan_ms=None, adaptive_dt=True, pulses=None):
    import hal_esp32
    e = engine_module.PLCEngine()
    e.scan_time_ms = int(scan_ms or profile.get("scan_ms_default", 500))
    e.adaptive_dt = adaptive_dt
    if gpio_cfg:
        e.reload_gpio_config(gpio_cfg)
    if analog_cfg:
        e.reload_analog_config(analog_cfg)
    e.load_program(program)
    hal = hal_esp32.Esp32Hal(e, profile, pulses=pulses)
    return e, hal


def main(port=80):
    import plc_engine_mp
    import server_mp
    profile = load_json("board.json", {})
    program = load_json("program.json", [])
    cfg = load_json("config.json", {})
    try:
        import netboot
        netboot.start(cfg, profile)         # Ethernet / Wi-Fi / IP fixe / NTP / fuseau (sans effet hors carte)
    except ImportError:
        netboot = None
    e, hal = build(plc_engine_mp, profile, program,
                   load_json("gpio_config.json"), load_json("analog_config.json"),
                   pulses=cfg.get("pulses"))
    if program:
        e.start()                      # sans programme déployé : les sorties restent relâchées

    def reboot():
        import machine
        machine.reset()
    srv = server_mp.Server(e, hal, profile, token=cfg.get("token"), on_reboot=reboot,
                           open_writes=bool(cfg.get("open_writes", False)))
    try:
        import asyncio
    except ImportError:
        import uasyncio as asyncio
    tasks = []
    services = None
    if cfg.get("web", True):
        try:
            import web_mp
            import services_mp
            web = web_mp.Web(e, hal, cfg, token=cfg.get("token"))
            web.srv = srv
            srv.web = web
            srv.on_program.append(web.on_program)
            tg = mqtt = None
            tgc = cfg.get("telegram") or {}
            if tgc.get("enabled") and tgc.get("token"):
                import tg_mp
                tg = tg_mp.Bot(e, tgc, web, srv)
                web.tg = tg
                tasks.append(tg.run())
            mc = cfg.get("mqtt") or {}
            if mc.get("enabled"):
                import mqtt_mp
                mqtt = mqtt_mp.MQTT(e, mc)
                mqtt.configure_blocks(e.program)
                srv.on_program.append(mqtt.configure_blocks)
                tasks.append(mqtt.run())
            services = services_mp.Services(e, web, tg, mqtt)
            gc = cfg.get("guest") or {}
            if gc.get("enabled", True):
                import guest_mp
                tasks.append(guest_mp.Guest(web, srv).serve(int(gc.get("port", cfg.get("port", port) + 1))))
        except Exception as ex:
            print("[runtime] services web indisponibles :", ex)

    def extra():
        d = {}
        if netboot:
            d["network"] = netboot.status()
        if hal.pulses:
            d["pulses"] = {it[1]: it[0][0] for it in hal.pulses.items}
        if services:
            d.update(services.info())
        return d
    srv.extra_info = extra

    async def run_all():
        for t in tasks:
            asyncio.create_task(t)
        await srv.serve(port=cfg.get("port", port))
    asyncio.run(run_all())
