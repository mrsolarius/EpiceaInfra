#!/usr/bin/env python3
"""Métriques des disques et pools ZFS pour le collecteur textfile du node exporter.

Lancé chaque minute (timer systemd). Tout est redécouvert à chaque passage :
un disque ajouté, retiré ou remplacé apparaît ou disparaît sans configuration.

  disk_info{device,model,serial,transport,rotational,pool}   1 par disque connecté
  disk_size_bytes / disk_used_bytes{device}                  taille et données sur le disque
  disk_spinning{device}                                      1 actif, 0 en veille (standby)
  zfs_pool_*{pool}                                           taille, occupation, fragmentation, santé
  zfs_pool_device_*{pool,vdev,device}                        état et erreurs de chaque disque d'un pool
  zfs_dataset_*{dataset,pool}                                occupation de chaque dataset

disk_used_bytes : pour un disque d'un RAIDZ, ZFS ne donne l'occupation que pour le groupe
(parité comprise) ; elle est répartie à parts égales entre ses disques, ce qui correspond
à la façon dont RAIDZ écrit. Pour un disque hors ZFS, c'est la somme de ses systèmes de fichiers.
"""
import json
import os
import subprocess
import tempfile
import time

OUT_DIR = os.environ.get("TEXTFILE_DIR", "/var/lib/prometheus/node-exporter")
OUT_FILE = os.path.join(OUT_DIR, "disks.prom")


def esc(value):
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def run(*args):
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None


def num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def base_disk(path):
    """/dev/sda1 -> sda, /dev/nvme0n1p2 -> nvme0n1 (via sysfs, quel que soit le type de disque)."""
    name = os.path.basename(os.path.realpath(path))
    if os.path.exists(f"/sys/class/block/{name}/partition"):
        parent = os.path.basename(os.path.dirname(os.path.realpath(f"/sys/class/block/{name}")))
        return parent
    return name


class Metrics:
    def __init__(self):
        self.families = {}

    def add(self, name, help_text, labels, value, mtype="gauge"):
        family = self.families.setdefault(name, {"help": help_text, "type": mtype, "samples": []})
        label_str = ",".join(f'{k}="{esc(v)}"' for k, v in labels.items())
        family["samples"].append(f"{name}{{{label_str}}} {value}" if label_str else f"{name} {value}")

    def render(self):
        lines = []
        for name, family in self.families.items():
            lines.append(f"# HELP {name} {family['help']}")
            lines.append(f"# TYPE {name} {family['type']}")
            lines.extend(family["samples"])
        return "\n".join(lines) + "\n"


def collect_pools(m):
    """Pools : occupation et santé. Retourne {disque: (pool, vdev, taille, occupation estimée)}."""
    disks = {}
    res = run("zpool", "list", "-Hp", "-o", "name,size,alloc,free,frag,cap,health")
    if res is None or res.returncode != 0:
        return disks
    for line in res.stdout.splitlines():
        name, size, alloc, free, frag, cap, health = line.split("\t")
        labels = {"pool": name}
        m.add("zfs_pool_size_bytes", "Taille brute du pool (parité comprise)", labels, size)
        m.add("zfs_pool_allocated_bytes", "Espace brut occupé (parité comprise)", labels, alloc)
        m.add("zfs_pool_free_bytes", "Espace brut libre", labels, free)
        m.add("zfs_pool_capacity_ratio", "Taux de remplissage du pool (0-1)", labels, int(cap) / 100)
        if num(frag) is not None:
            m.add("zfs_pool_fragmentation_ratio", "Fragmentation de l'espace libre (0-1)", labels, int(frag) / 100)
        m.add("zfs_pool_health", "Santé du pool (1 sur la valeur courante)", {"pool": name, "health": health}, 1)
        m.add("zfs_pool_online", "1 si le pool est ONLINE", labels, int(health == "ONLINE"))

    # Arborescence : pool > vdev (raidz, mirror) > disques. -L -P : chemins /dev/sdX réels
    res = run("zpool", "list", "-vHPLp")
    if res is None or res.returncode != 0:
        return disks
    pool = vdev = None
    vdev_alloc = {}
    vdev_members = {}
    leaves = []
    for line in res.stdout.splitlines():
        cols = line.split("\t")
        if cols[0]:  # ligne de pool
            pool, vdev = cols[0], None
            continue
        # colonnes : "", nom, size, alloc, free, ckpoint, expandsz, frag, cap, dedup, health, altroot
        name, size, alloc, health = cols[1], cols[2], cols[3], cols[10]
        if name in ("logs", "cache", "spares", "special", "dedup"):
            vdev = name
            continue
        if name.startswith("/dev/"):
            group = vdev or "disk"  # disque seul : pas de raidz/mirror au-dessus
            leaves.append((pool, group, name, size, alloc, health))
            vdev_members.setdefault((pool, group), []).append(name)
        else:
            vdev = name
            vdev_alloc[(pool, vdev)] = num(alloc)

    for pool, group, path, size, alloc, health in leaves:
        device = base_disk(path)
        labels = {"pool": pool, "vdev": group, "device": device}
        m.add("zfs_pool_device_online", "1 si le disque est ONLINE dans son pool", labels, int(health == "ONLINE"))
        m.add("zfs_pool_device_state", "État du disque dans le pool (1 sur la valeur courante)",
              {**labels, "state": health}, 1)
        used = num(alloc)
        if used is None and (pool, group) in vdev_alloc and vdev_alloc[(pool, group)] is not None:
            used = vdev_alloc[(pool, group)] / len(vdev_members[(pool, group)])
        disks[device] = (pool, used)

    # Erreurs de lecture / écriture / checksum par disque
    res = run("zpool", "status", "-j", "--json-int", "-P", "-L")
    if res is not None and res.returncode == 0:
        try:
            data = json.loads(res.stdout)
        except ValueError:
            data = {}

        def walk(pool_name, node, parent):
            for child in (node.get("vdevs") or {}).values():
                if child.get("name", "").startswith("/dev/"):
                    labels = {"pool": pool_name, "vdev": parent or "disk", "device": base_disk(child["name"])}
                    for kind in ("read", "write", "checksum"):
                        m.add(f"zfs_pool_device_{kind}_errors", f"Erreurs de {kind} vues par ZFS", labels,
                              child.get(f"{kind}_errors", 0))
                else:
                    walk(pool_name, child, child.get("name", parent))

        for pool_name, pool_data in (data.get("pools") or {}).items():
            for root in (pool_data.get("vdevs") or {}).values():
                walk(pool_name, root, None)
    return disks


def collect_datasets(m):
    res = run("zfs", "list", "-Hp", "-t", "filesystem", "-o", "name,used,avail,refer,mountpoint")
    if res is None or res.returncode != 0:
        return
    for line in res.stdout.splitlines():
        name, used, avail, refer, mountpoint = line.split("\t")
        labels = {"dataset": name, "pool": name.split("/")[0], "mountpoint": mountpoint}
        m.add("zfs_dataset_used_bytes", "Espace utile occupé par le dataset et ses enfants", labels, used)
        m.add("zfs_dataset_available_bytes", "Espace utile encore disponible pour le dataset", labels, avail)
        m.add("zfs_dataset_referenced_bytes", "Données du dataset lui-même (hors snapshots)", labels, refer)


def collect_disks(m, zfs_disks):
    res = run("lsblk", "-J", "-b", "-o", "NAME,TYPE,SIZE,MODEL,SERIAL,TRAN,ROTA,FSTYPE,FSUSED,MOUNTPOINT")
    if res is None or res.returncode != 0:
        return
    for dev in json.loads(res.stdout).get("blockdevices", []):
        if dev.get("type") != "disk" or dev["name"].startswith(("loop", "zram", "ram")):
            continue
        name = dev["name"]
        pool, zfs_used = zfs_disks.get(name, ("", None))
        rotational = dev.get("rota") in (True, "1", 1)
        labels = {"device": name}
        m.add("disk_info", "Disque connecté (1) et ses caractéristiques", {
            "device": name,
            "model": (dev.get("model") or "").strip(),
            "serial": (dev.get("serial") or "").strip(),
            "transport": dev.get("tran") or "",
            "rotational": "1" if rotational else "0",
            "pool": pool,
        }, 1)
        m.add("disk_size_bytes", "Taille du disque", labels, dev.get("size") or 0)

        # Occupation : estimation ZFS, sinon somme des systèmes de fichiers montés
        used = zfs_used
        if used is None:
            parts = [dev] + (dev.get("children") or [])
            fs_used = [num(p.get("fsused")) for p in parts if p.get("mountpoint") and num(p.get("fsused"))]
            used = sum(fs_used) if fs_used else None
        if used is not None:
            m.add("disk_used_bytes", "Données sur le disque (estimation pour un RAIDZ)", labels, int(used))

        # Veille : smartctl -n standby ne réveille pas le disque ; bit 1 du code retour = en veille
        if rotational:
            r = run("smartctl", "-n", "standby", "-i", f"/dev/{name}")
            if r is not None:
                m.add("disk_spinning", "1 si le disque tourne, 0 s'il est en veille", labels,
                      0 if r.returncode & 2 and "STANDBY" in r.stdout.upper() else 1)
        else:
            m.add("disk_spinning", "1 si le disque tourne, 0 s'il est en veille", labels, 1)


def main():
    m = Metrics()
    zfs_disks = collect_pools(m)
    collect_datasets(m)
    collect_disks(m, zfs_disks)
    m.add("disk_metrics_last_run_timestamp_seconds", "Dernier passage du script", {}, int(time.time()))

    os.makedirs(OUT_DIR, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=OUT_DIR, prefix=".disks.")
    with os.fdopen(fd, "w") as f:
        f.write(m.render())
    os.chmod(tmp, 0o644)
    os.replace(tmp, OUT_FILE)


if __name__ == "__main__":
    main()
