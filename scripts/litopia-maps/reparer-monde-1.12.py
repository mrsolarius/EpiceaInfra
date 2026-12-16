#!/usr/bin/env python3
"""Prépare un monde 1.11/1.12 à la conversion vers 1.13 : copie ses régions en marquant chaque
chunk comme peuplé et éclairé. Sans cela, Minecraft vide les chunks où TerrainPopulated ou
LightPopulated vaut 0 (74 % de la surface de la saison 2).

Usage : reparer-monde-1.12.py <monde source> <monde cible> [région...]
La source n'est jamais modifiée. Ensuite :
  1. copier level.dat, data, playerdata, stats et uid.dat dans la cible ;
  2. convertir avec le serveur officiel 1.13.2 et Java 8 : java -jar server.jar nogui --forceUpgrade
     (monde cible nommé world à côté de server.jar), puis « stop » une fois « Done » affiché ;
  3. déposer le résultat dans tank/litopia-worlds/<saison> et lancer
     make maps-render MAPS=<saison> FORCE=<saison>."""
import os, struct, sys, zlib, gzip
from multiprocessing import Pool
T = b"\x01\x00\x10TerrainPopulated"; L = b"\x01\x00\x0eLightPopulated"; LEVEL = b"\x0a\x00\x05Level"
def mark(data, tag):
    i = data.find(tag)
    if i < 0:
        j = data.find(LEVEL)
        if j < 0: raise ValueError("pas de Level")
        j += len(LEVEL); return data[:j] + tag + b"\x01" + data[j:], 1
    p = i + len(tag)
    return (data, 0) if data[p] == 1 else (data[:p] + b"\x01" + data[p+1:], 1)
def region(a):
    src, dst = a; buf = open(src, "rb").read()
    n = fixed = bad = 0
    if len(buf) < 8192: return 0, 0, 0
    locs = bytearray(4096); out = []; sector = 2
    for i in range(1024):
        loc = struct.unpack_from(">I", buf, 4*i)[0]
        if not loc: continue
        try:
            o = (loc >> 8) * 4096; ln, comp = struct.unpack_from(">IB", buf, o); raw = buf[o+5:o+4+ln]
            d = zlib.decompress(raw) if comp == 2 else gzip.decompress(raw)
            d, a1 = mark(d, T); d, a2 = mark(d, L)
        except Exception: bad += 1; continue
        c = zlib.compress(d, 6); blob = struct.pack(">IB", len(c) + 1, 2) + c
        blob += b"\0" * (-len(blob) % 4096); k = len(blob) // 4096
        if k > 255: bad += 1; continue
        struct.pack_into(">I", locs, 4*i, (sector << 8) | k); out.append(blob); sector += k
        n += 1; fixed += 1 if a1 or a2 else 0
    with open(dst, "wb") as f: f.write(bytes(locs)); f.write(buf[4096:8192]); f.writelines(out)
    return n, fixed, bad
if __name__ == "__main__":
    S, D = sys.argv[1:3]; only = set(sys.argv[3:])
    for sub in ("region", "DIM-1/region", "DIM1/region"):
        os.makedirs(f"{D}/{sub}", exist_ok=True)
        jobs = [(f"{S}/{sub}/{f}", f"{D}/{sub}/{f}") for f in sorted(os.listdir(f"{S}/{sub}")) if f.endswith(".mca") and (not only or f"{sub}/{f}" in only)]
        with Pool(6) as p: r = p.map(region, jobs, 4)
        print(f"{sub:13s} régions {len(jobs):5d} | chunks {sum(x[0] for x in r):7d} | remis valides {sum(x[1] for x in r):7d} | illisibles {sum(x[2] for x in r)}", flush=True)
