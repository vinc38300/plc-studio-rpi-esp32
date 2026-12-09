"""core/boards.py — profils de cartes cibles (RPi, ESP32-S3, ESP32-P4…).

Les profils sont des fichiers JSON dans resources/boards/. Ajouter une carte = ajouter un fichier, sans toucher au code.
"""
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BOARDS_DIR = os.path.join(ROOT, "resources", "boards")


def list_boards(target: str = None) -> list:
    """Liste des profils [{id, label, target, mcu, path}], filtrée par cible ('rpi' | 'esp32')."""
    out = []
    try:
        names = sorted(os.listdir(BOARDS_DIR))
    except OSError:
        return out
    for n in names:
        if not n.endswith(".json"):
            continue
        try:
            with open(os.path.join(BOARDS_DIR, n), encoding="utf-8") as f:
                d = json.load(f)
        except Exception:
            continue
        if target and d.get("target") != target:
            continue
        out.append({"id": d.get("id", n[:-5]), "label": d.get("label", n), "target": d.get("target", "rpi"),
                    "mcu": d.get("mcu"), "path": os.path.join(BOARDS_DIR, n)})
    return out


def get_board(board_id: str) -> dict:
    for b in list_boards():
        if b["id"] == board_id:
            with open(b["path"], encoding="utf-8") as f:
                return json.load(f)
    raise KeyError("profil de carte inconnu : %s" % board_id)


def unmapped_gpio(profile: dict, gpio_config: dict) -> list:
    """Identifiants logiques (BCM) du projet qui n'ont pas de GPIO ESP32 dans le profil."""
    m = {}
    l2p = profile.get("logical_to_physical", {})
    for sect in ("relay_k", "tor"):
        for e in l2p.get(sect, {}).values():
            if e.get("esp_gpio") is not None:
                m[int(e["logical"])] = int(e["esp_gpio"])
    return sorted(int(p) for p in (gpio_config or {}) if int(p) not in m)
