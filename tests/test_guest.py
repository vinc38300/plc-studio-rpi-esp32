#!/usr/bin/env python3
"""Tests de la page « Invité » (rpi_server/guest.py) — sans matériel ni serveur réel."""
import json, os, sys, tempfile, time
from pathlib import Path
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "rpi_server"))
import guest
from flask import Flask, request, jsonify

ok = True
def check(label, cond):
    global ok
    print(("OK    " if cond else "ECHEC ") + label)
    ok = ok and bool(cond)

# ── Reconnaissance du nom ────────────────────────────────────────────────────
for n in ("Invité", "invités", "INVITE", "🌐 Invité", "Guest", " guests "):
    check(f"nom reconnu : {n!r}", guest.is_guest_name(n))
for n in ("Page invité", "Invitation", "Vue principale", "", None):
    check(f"nom NON reconnu : {n!r}", not guest.is_guest_name(n))

# ── Politique : liste blanche issue des widgets ──────────────────────────────
page = {"name": "Invité", "widgets": [
    {"type": "dv_toggle", "varRef": "Chauffage coupé"},
    {"type": "button", "action": "pulse_dv", "varRef": "Impulsion"},
    {"type": "button", "action": "plc_stop", "varRef": "x"},            # jamais autorisé
    {"type": "setpoint", "varRef": "Consigne", "min": 5, "max": 25},
    {"type": "relay", "varRef": "11"},
    {"type": "value", "varRef": "RF100"},                               # affichage seul
    {"type": "nav_page", "target": 1},                                  # retiré
]}
p = guest.Policy(page)
check("DV de la page autorisée (casse ignorée)", p.can_dv("chauffage coupé") and p.can_dv("Impulsion"))
check("bouton plc_stop jamais autorisé", not p.can_dv("x"))
check("DV hors page refusée", not p.can_dv("Forçage DT 10/11"))
check("consigne autorisée et bornée", p.can_av("Consigne") and p.clamp("Consigne", 99) == 25 and p.clamp("Consigne", -3) == 5)
check("GPIO : seulement la broche du relais", p.pins == {11})
check("valeur d'affichage non inscriptible", not p.can_reg("RF100") and not p.can_av("RF100"))
check("navigation retirée de la page servie", all(w["type"] != "nav_page" for w in p.page["widgets"]))
s = {"running": True, "cycle": 5, "error": "boom", "ts": 1,
     "dv_vars": {"chauffage coupé": True, "secret": True},
     "av_vars": {"consigne": 20.0, "autre": 1.0}, "registers": {"RF100": 3, "RF101": 9},
     "gpio": {"11": {"state": True}, "13": {"state": False}}, "analog": {}, "memory": {}}
f = p.filter_state(s)
check("état filtré : seules les variables de la page", list(f["dv_vars"]) == ["chauffage coupé"]
      and list(f["av_vars"]) == ["consigne"] and list(f["registers"]) == ["RF100"] and list(f["gpio"]) == ["11"])
check("erreur interne non divulguée", f["error"] is True)

# ── Serveur invité avec un faux serveur principal ────────────────────────────
tmp = Path(tempfile.mkdtemp())
(tmp / "templates").mkdir(); (tmp / "static").mkdir()
(tmp / "templates" / "synoptic.html").write_text(
    '<html><head><script src="https://cdnjs/socket.io.min.js"></script></head>'
    '<body>{% if mobile %}m{% endif %}</body></html>', encoding="utf-8")
(tmp / "static" / "synoptic_canvas.js").write_text("//js", encoding="utf-8")
(tmp / "synoptic.json").write_text(json.dumps({"pages": [{"name": "Vue", "widgets": []}, page]}))
main = Flask("main"); calls = []
@main.route("/api/av/write", methods=["POST"])
def api_av_write(): calls.append(("av", request.json)); return jsonify(ok=True)
@main.route("/api/dv/write", methods=["POST"])
def api_dv_write(): calls.append(("dv", request.json)); return jsonify(ok=True)
@main.route("/api/gpio/write", methods=["POST"])
def api_gpio_write(): calls.append(("gpio", request.json)); return jsonify(ok=True)
@main.route("/api/memory/write", methods=["POST"])
def api_mem_write(): calls.append(("mem", request.json)); return jsonify(ok=True)
@main.route("/api/register/write", methods=["POST"])
def api_reg_write(): calls.append(("reg", request.json)); return jsonify(ok=True)

c = guest.create_app(tmp, main, lambda: s).test_client()
check("page servie sans socket.io ni barre d'outils", b"socket.io" not in c.get("/").data
      and b"#toolbar" in c.get("/").data)
syn = c.get("/api/synoptic").get_json()
check("une seule page servie : Invité", [q["name"] for q in syn["pages"]] == ["Invité"] and not syn["showNavBar"])
check("autres routes inexistantes", all(c.get(u).status_code == 404 for u in
      ("/scada", "/synoptic", "/api/program", "/api/recipes", "/api/analog")))
check("écriture du synoptique impossible", c.post("/api/synoptic", json={}).status_code == 405)
check("démarrage du PLC impossible", c.post("/api/plc/start", json={}).status_code == 404)
r = c.post("/api/av/write", json={"varname": "Consigne", "value": 99})
check("consigne bornée avant d'atteindre le serveur principal", r.status_code == 200 and calls[-1] == ("av", {"varname": "Consigne", "value": 25.0}))
n = len(calls)
check("commandes hors liste blanche refusées (403) et jamais relayées",
      c.post("/api/dv/write", json={"varname": "secret", "value": 1}).status_code == 403
      and c.post("/api/gpio/write", json={"pin": 13, "value": 1}).status_code == 403
      and c.post("/api/memory/write", json={"ref": "M3", "value": 1}).status_code == 403
      and c.post("/api/register/write", json={"ref": "RF100", "value": 1}).status_code == 403
      and len(calls) == n)
check("relais de la page autorisé", c.post("/api/gpio/write", json={"pin": 11, "value": 1}).status_code == 200)
(tmp / "synoptic.json").write_text(json.dumps({"pages": [{"name": "Vue", "widgets": []}]}))
check("page supprimée : tout renvoie 404", c.get("/").status_code == 404 and c.get("/api/state").status_code == 404)

print("\nRésultat : " + ("tous les tests passent" if ok else "ÉCHEC"))
sys.exit(0 if ok else 1)
