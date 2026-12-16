#!/usr/bin/env python3
"""Métriques du rendu des cartes archivées de Litopia, pour le collecteur textfile du node exporter.

Lancé chaque minute par litopia-maps-metrics.timer. Trois sources :
  - api/index.json        : les cartes attendues (générées par Ansible) ;
  - render-events.log     : ce que le script de rendu a fait (une ligne par événement) ;
  - le conteneur de rendu : l'avancement de la carte en cours, lu dans ses dernières lignes.
"""
import json
import os
import re
import subprocess
import time

DIR = os.environ.get("LITOPIA_MAPS_DIR", "/opt/epicea/docker/litopia-maps")
WEB = os.environ.get("LITOPIA_MAPS_WEB", "/mnt/tank/litopia-maps/web")
WORLDS = os.environ.get("LITOPIA_MAPS_WORLDS", "/mnt/tank/litopia-worlds")
OUT_DIR = os.environ.get("TEXTFILE_DIR", "/var/lib/prometheus/node-exporter")
UNIT = "litopia-maps-render.service"
CONTAINER = "litopia-maps-render"

# État d'une carte (litopia_maps_map_state) : les libellés sont dans le tableau de bord
NEVER, QUEUED, RUNNING, DONE, FAILED, NO_WORLD, INTERRUPTED = range(7)
TERMINAL = {"done": DONE, "failed": FAILED, "skipped": NO_WORLD, "interrupted": INTERRUPTED}
# « 4 days », « 1.2 hours », « 57 minutes » : durée restante annoncée par BlueMap
UNITS = {"second": 1, "minute": 60, "hour": 3600, "day": 86400}
PROGRESS = re.compile(r"(?:updating|preparing) map '([^']+)'(?: update)?: ([\d.]+)%(?: \(ETA: ([\d.,]+) (\w+?)s?\))?")


def esc(value):
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def metric(name, labels, value):
    lbl = ",".join(f'{k}="{esc(v)}"' for k, v in labels.items())
    return f"{name}{{{lbl}}} {value}" if lbl else f"{name} {value}"


def run(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def load_maps():
    try:
        with open(os.path.join(DIR, "api", "index.json"), encoding="utf-8") as f:
            return json.load(f).get("maps", [])
    except (OSError, ValueError):
        return []


def load_events():
    """Dernier état connu de chaque carte et description du lancement en cours."""
    maps = {}
    current_run = {"start": 0, "queued": []}
    try:
        with open(os.path.join(DIR, "render-events.log"), encoding="utf-8") as f:
            for raw in f:
                parts = raw.rstrip("\n").split("\t")
                if len(parts) < 2 or not parts[0].isdigit():
                    continue
                ts, event, name = int(parts[0]), parts[1], parts[2] if len(parts) > 2 else ""
                if event == "run_start":
                    current_run = {"start": ts, "queued": []}
                    continue
                if not name:
                    continue
                state = maps.setdefault(name, {"pending": False, "started": 0, "terminal": None, "ended": 0, "duration": 0})
                if event == "queued":
                    state["pending"] = True
                    current_run["queued"].append(name)
                elif event == "start":
                    state["started"] = ts
                    state["running"] = True
                elif event in TERMINAL:
                    state["pending"] = False
                    state["running"] = False
                    state["terminal"] = TERMINAL[event]
                    state["ended"] = ts
                    if event == "done" and state["started"]:
                        state["duration"] = ts - state["started"]
    except OSError:
        pass
    return maps, current_run


def progress():
    """Carte en cours, avancement (0 à 1) et secondes restantes, d'après le conteneur de rendu."""
    for line in reversed(run(["docker", "logs", "--tail", "40", CONTAINER]).splitlines()):
        m = PROGRESS.search(line)
        if m:
            eta = None
            if m.group(3):
                eta = float(m.group(3).replace(",", ".")) * UNITS.get(m.group(4), 0) or None
            return m.group(1), float(m.group(2)) / 100, eta
    return None, None, None


def disk(path):
    try:
        st = os.statvfs(path)
        return (st.f_blocks - st.f_bfree) * st.f_frsize, st.f_bavail * st.f_frsize
    except OSError:
        return None, None


def main():
    now = int(time.time())
    running = run(["systemctl", "is-active", UNIT]).strip() == "active"
    events, current_run = load_events()
    lines = [
        "# HELP litopia_maps_render_running Le service de rendu des cartes tourne (1) ou non (0).",
        "# TYPE litopia_maps_render_running gauge",
        metric("litopia_maps_render_running", {}, int(running)),
        "# HELP litopia_maps_map_state État de chaque carte : 0 jamais rendue, 1 en attente, 2 en cours, 3 terminée, 4 échec, 5 monde absent, 6 interrompue.",
        "# TYPE litopia_maps_map_state gauge",
    ]
    timestamps, durations = [], []
    for m in load_maps():
        labels = {"map": m["id"], "season": m.get("season", ""), "dimension": m.get("dimension", "")}
        ev = events.get(m["id"])
        settings = os.path.join(WEB, "maps", m["id"], "settings.json")
        state, ended, duration = NEVER, 0, 0
        if ev:
            ended, duration = ev["ended"], ev["duration"]
            if ev.get("running"):
                state = RUNNING if running else INTERRUPTED
            elif ev["pending"] and running and m["id"] in current_run["queued"]:
                state = QUEUED
            elif ev["terminal"] is not None:
                state = ev["terminal"]
        if state == NEVER and os.path.exists(settings):
            # Rendue avant la mise en place de ce suivi : la date est celle du dernier passage de BlueMap
            state, ended = DONE, int(os.path.getmtime(settings))
        lines.append(metric("litopia_maps_map_state", labels, state))
        if ended:
            timestamps.append(metric("litopia_maps_map_last_render_timestamp_seconds", labels, ended))
        if duration:
            durations.append(metric("litopia_maps_map_last_render_duration_seconds", labels, duration))
    lines += ["# HELP litopia_maps_map_last_render_timestamp_seconds Fin du dernier passage du rendu sur la carte.",
              "# TYPE litopia_maps_map_last_render_timestamp_seconds gauge"] + timestamps
    lines += ["# HELP litopia_maps_map_last_render_duration_seconds Durée du dernier rendu terminé de la carte.",
              "# TYPE litopia_maps_map_last_render_duration_seconds gauge"] + durations

    queued = current_run["queued"] if running else []
    counts = {"total": len(queued), "done": 0, "failed": 0, "skipped": 0}
    for name in queued:
        ev = events.get(name, {})
        if not ev.get("pending") and not ev.get("running") and ev.get("ended", 0) >= current_run["start"]:
            key = {DONE: "done", FAILED: "failed", NO_WORLD: "skipped"}.get(ev.get("terminal"))
            if key:
                counts[key] += 1
    counts["remaining"] = counts["total"] - counts["done"] - counts["failed"] - counts["skipped"]
    lines += ["# HELP litopia_maps_render_queue_maps Cartes du lancement en cours, par état.",
              "# TYPE litopia_maps_render_queue_maps gauge"]
    lines += [metric("litopia_maps_render_queue_maps", {"state": k}, v) for k, v in counts.items()]
    lines += ["# HELP litopia_maps_render_run_start_timestamp_seconds Début du lancement en cours.",
              "# TYPE litopia_maps_render_run_start_timestamp_seconds gauge",
              metric("litopia_maps_render_run_start_timestamp_seconds", {}, current_run["start"] if running else 0)]

    lines += ["# HELP litopia_maps_render_progress_ratio Avancement de la carte en cours (0 à 1).",
              "# TYPE litopia_maps_render_progress_ratio gauge",
              "# HELP litopia_maps_render_eta_seconds Temps restant annoncé par BlueMap pour la carte en cours.",
              "# TYPE litopia_maps_render_eta_seconds gauge"]
    if running:
        name, ratio, eta = progress()
        if name:
            lines.append(metric("litopia_maps_render_progress_ratio", {"map": name}, ratio))
            if eta:
                lines.append(metric("litopia_maps_render_eta_seconds", {"map": name}, int(eta)))

    for name, path in (("tiles", WEB), ("worlds", WORLDS)):
        used, avail = disk(path)
        if used is not None:
            lines += [f"# HELP litopia_maps_{name}_bytes Espace occupé par le dataset.",
                      f"# TYPE litopia_maps_{name}_bytes gauge",
                      metric(f"litopia_maps_{name}_bytes", {}, used),
                      metric(f"litopia_maps_{name}_avail_bytes", {}, avail)]
    lines += ["# HELP litopia_maps_metrics_timestamp_seconds Dernier passage de ce collecteur.",
              "# TYPE litopia_maps_metrics_timestamp_seconds gauge",
              metric("litopia_maps_metrics_timestamp_seconds", {}, now)]

    path = os.path.join(OUT_DIR, "litopia_maps.prom")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)  # atomique : le node exporter ne lit jamais un fichier à moitié écrit


if __name__ == "__main__":
    main()
