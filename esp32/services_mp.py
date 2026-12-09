"""Services de l'ESP32 branchés sur le scan du moteur sans le modifier : historique, Telegram, MQTT.

Le moteur (plc_engine_mp) appelle on_update(snapshot) après chaque scan ; Services s'y accroche (en plus du HAL).
"""


class Services:
    def __init__(self, engine, web=None, tg=None, mqtt=None):
        self.e, self.web, self.tg, self.mqtt = engine, web, tg, mqtt
        prev = engine.on_update

        def after(snap):
            if prev:
                prev(snap)
            try:
                if self.web:
                    self.web.hist.sample(self.e, snap=snap)
                if self.tg:
                    self.tg.on_scan(self.web.cal.apply_snapshot(snap) if self.web else snap)
                if self.mqtt:
                    self.mqtt.on_scan(snap)
            except Exception as ex:
                print("[services]", ex)
        engine.on_update = after

    def info(self):
        out = {}
        if self.tg:
            out["telegram"] = {"enabled": self.tg.enabled, "running": bool(self.tg.running), "queue": len(self.tg._q)}
        if self.mqtt:
            out["mqtt"] = {"enabled": self.mqtt.enabled, "connected": self.mqtt.connected,
                           "subs": len(self.mqtt.subs), "pubs": len(self.mqtt.pubs)}
        if self.web:
            out["history"] = {"series": len(self.web.hist.series), "points": self.web.hist.count}
            out["auth"] = self.web.auth.enabled
        return out
