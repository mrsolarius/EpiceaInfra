#!/usr/bin/env python3
"""Reprise des utilisateurs et de l'historique de l'ancien Jellyfin (10.10, natif) dans le nouveau (Docker).

Appelé par restore-on-srv-main.sh jellyfin, qui fournit les deux bases de l'ancien serveur.

  jellyfin-import.py api       --old DIR --url URL --api-key KEY
      Crée les comptes absents (droits admin/caché/désactivé, langues, lecture), puis reporte
      vus, positions de reprise et favoris sur les médias retrouvés par leur chemin.
  jellyfin-import.py passwords --old DIR --db NOUVELLE_BASE [--check]
      Recopie le hachage du mot de passe dans les comptes qui n'en ont pas (Jellyfin arrêté) ; un
      hachage à l'ancien format, que Jellyfin 10.11 refuse, est remplacé par un mot de passe provisoire.
      --check : affiche seulement le nombre de comptes concernés.

Relançable : un compte existant n'est pas modifié (sauf s'il n'a pas de mot de passe), et un média
déjà à jour ou lu depuis sur le nouveau serveur est laissé tel quel.
"""
import argparse
import datetime as dt
import hashlib
import json
import secrets
import sqlite3
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid

# Anciens chemins (Jellyfin natif sur datastore) -> chemins vus par le conteneur
PATH_MAP = [
    ("/home/louis/Mediatheque/Films", "/media/movies"),
    ("/home/louis/Mediatheque/Series", "/media/shows"),
    ("/home/louis/Mediatheque/Musiques", "/media/music"),
]
MEDIA_TYPES = {"Movie", "Episode", "Audio", "Video", "MusicVideo"}
FOLDER_TYPES = {"Series", "Season", "MusicAlbum", "BoxSet"}  # seul le favori est repris
SUBTITLE_MODES = ["Default", "Always", "OnlyForced", "None", "Smart"]
# Jellyfin.Data.Enums.PermissionKind
PERMISSIONS = {0: "IsAdministrator", 1: "IsHidden", 2: "IsDisabled"}


def log(msg):
    print(msg, flush=True)


def ro(path):
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def name_key(name):
    return name.strip().casefold()


def parse_date(value):
    """Dates SQLite (« 2022-05-22 18:10:38.3453849Z ») ou API (« 2022-05-22T18:10:38.3453849Z »)."""
    if not value:
        return None
    s = value.replace(" ", "T").rstrip("Z")
    s = s.split("+")[0]
    if "." in s:
        head, frac = s.split(".", 1)
        s = f"{head}.{frac[:6]}"
    try:
        return dt.datetime.fromisoformat(s)
    except ValueError:
        return None


def iso(d):
    return d.strftime("%Y-%m-%dT%H:%M:%S.%fZ") if d else None


def new_path(old):
    for src, dst in PATH_MAP:
        if old == src or old.startswith(src + "/"):
            return dst + old[len(src):]
    return None


# ----------------------------------------------------------------------------
# Ancien serveur
# ----------------------------------------------------------------------------
def old_users(old_dir):
    db = ro(f"{old_dir}/jellyfin.db")
    db.row_factory = sqlite3.Row
    perms = {}
    for r in db.execute("SELECT UserId, Kind, Value FROM Permissions"):
        if r["Kind"] in PERMISSIONS:
            perms.setdefault(r["UserId"].upper(), {})[PERMISSIONS[r["Kind"]]] = bool(r["Value"])
    users = []
    for r in db.execute("SELECT * FROM Users ORDER BY InternalId"):
        u = dict(r)
        u["Name"] = u["Username"].strip()
        u["Policy"] = perms.get(u["Id"].upper(), {})
        users.append(u)
    return users


def old_userdata(old_dir):
    """{InternalId utilisateur: {nouveau chemin: (type, played, count, fav, position, date)}}"""
    db = ro(f"{old_dir}/library.db")

    def prov(s):
        return dict(p.split("=", 1) for p in (s or "").split("|") if "=" in p)

    series = {g: prov(p) for g, p in db.execute(
        "SELECT guid, ProviderIds FROM TypedBaseItems WHERE type LIKE '%.Series'")}

    # Une donnée utilisateur est rangée sous l'une des clés de l'élément : clé principale, clé de
    # présentation, identifiant, identifiants externes, ou série + saison + épisode pour un épisode.
    index = {}

    def add(key, item):
        if key:
            index.setdefault(key, item)

    for guid, typ, path, udk, puk, pv, sid, season, ep in db.execute(
            "SELECT guid, type, Path, UserDataKey, PresentationUniqueKey, ProviderIds, SeriesId,"
            " ParentIndexNumber, IndexNumber FROM TypedBaseItems WHERE Path IS NOT NULL"):
        target = new_path(path)
        if not target:
            continue
        item = (typ.rsplit(".", 1)[-1], target)
        add(udk, item)
        add(puk, item)
        if isinstance(guid, bytes) and len(guid) == 16:
            add(str(uuid.UUID(bytes_le=guid)), item)
            add(str(uuid.UUID(bytes=guid)), item)
        for value in prov(pv).values():
            add(value, item)
        if item[0] == "Episode" and season is not None and ep is not None:
            for value in series.get(sid, {}).values():
                add(f"{value}{season:03d}{ep:03d}", item)

    data, unknown = {}, 0
    for key, uid, played, count, fav, pos, last in db.execute(
            "SELECT key, userId, played, playCount, isFavorite, playbackPositionTicks, lastPlayedDate"
            " FROM UserDatas WHERE played = 1 OR isFavorite = 1 OR playbackPositionTicks > 0"):
        if key not in index:
            unknown += 1  # média supprimé depuis, ou hors des trois bibliothèques
            continue
        typ, path = index[key]
        last = parse_date(last)
        cur = data.setdefault(uid, {}).get(path)
        if cur:  # plusieurs clés pour un même média : on fusionne
            newest = last if (last and (not cur[5] or last > cur[5])) else cur[5]
            pos = pos if newest == last else cur[4]
            played, count, fav = played or cur[1], max(count or 0, cur[2]), fav or cur[3]
            last = newest
        data[uid][path] = (typ, bool(played), count or 0, bool(fav), pos or 0, last)
    return data, unknown


# ----------------------------------------------------------------------------
# Nouveau serveur (API)
# ----------------------------------------------------------------------------
class Api:
    def __init__(self, url, key):
        self.url = url.rstrip("/")
        self.headers = {
            "Authorization": f'MediaBrowser Client="epicea-migration", Device="srv-main", '
                             f'DeviceId="epicea-migration", Version="1.0", Token="{key}"',
            "Content-Type": "application/json",
        }

    def call(self, method, path, body=None, **query):
        url = f"{self.url}{path}"
        if query:
            url += "?" + urllib.parse.urlencode(query)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers=self.headers)
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"{method} {path} : HTTP {e.code} {e.read()[:300]!r}") from None
        return json.loads(raw) if raw else None

    def items(self, user_id):
        start, out = 0, []
        while True:
            page = self.call("GET", "/Items", userId=user_id, Recursive="true", Fields="Path",
                             EnableImages="false", EnableUserData="true",
                             IncludeItemTypes=",".join(sorted(MEDIA_TYPES | FOLDER_TYPES)),
                             StartIndex=start, Limit=2000)
            out += page["Items"]
            start += len(page["Items"])
            if not page["Items"] or start >= page["TotalRecordCount"]:
                return out


def create_user(api, old):
    user = api.call("POST", "/Users/New", {"Name": old["Name"]})
    uid = user["Id"]
    if old["Policy"]:
        policy = api.call("GET", f"/Users/{uid}")["Policy"]
        policy.update(old["Policy"])
        api.call("POST", f"/Users/{uid}/Policy", policy)
    conf = api.call("GET", f"/Users/{uid}")["Configuration"]
    for field in ("AudioLanguagePreference", "SubtitleLanguagePreference"):
        if old[field]:
            conf[field] = old[field]
    for field in ("PlayDefaultAudioTrack", "RememberAudioSelections", "RememberSubtitleSelections",
                  "EnableNextEpisodeAutoPlay", "HidePlayedInLatest", "DisplayMissingEpisodes"):
        if old[field] is not None:
            conf[field] = bool(old[field])
    if old["SubtitleMode"] is not None and 0 <= old["SubtitleMode"] < len(SUBTITLE_MODES):
        conf["SubtitleMode"] = SUBTITLE_MODES[old["SubtitleMode"]]
    api.call("POST", f"/Users/{uid}/Configuration", conf)
    return uid


def plan_update(typ, old, current):
    """Valeurs à écrire, ou None si rien à faire."""
    _, played, count, fav, pos, last = old
    cur_last = parse_date(current.get("LastPlayedDate"))
    cur_fav = current.get("IsFavorite", False)
    if typ in FOLDER_TYPES or (cur_last and (not last or cur_last >= last)):
        # Dossier (marquer une série « vue » marquerait tous ses épisodes), ou média déjà lu sur le
        # nouveau serveur depuis (ou déjà importé) : on ne reprend que le favori.
        return {"IsFavorite": True} if fav and not cur_fav else None
    body = {
        "Played": played,
        "PlayCount": max(count, current.get("PlayCount", 0)),
        "IsFavorite": fav or cur_fav,
        "PlaybackPositionTicks": pos,
    }
    if all(current.get(k, 0 if k in ("PlayCount", "PlaybackPositionTicks") else False) == v
           for k, v in body.items()):
        return None  # déjà importé (média sans date de lecture)
    if last:
        body["LastPlayedDate"] = iso(last)
    return body


def run_api(args):
    api = Api(args.url, args.api_key)
    users = old_users(args.old)
    history, unknown = old_userdata(args.old)
    log(f"Ancien serveur : {len(users)} comptes, "
        f"{sum(len(v) for v in history.values())} vus/positions/favoris à reprendre "
        f"({unknown} concernent des médias qui n'existent plus)")

    existing = {name_key(u["Name"]): u["Id"] for u in api.call("GET", "/Users")}
    sample = api.call("GET", "/Items", Recursive="true", IncludeItemTypes="Movie,Episode,Audio",
                      Limit=1, EnableTotalRecordCount="true")["TotalRecordCount"]
    if not sample:
        sys.exit("ERREUR : aucun média dans le nouveau Jellyfin. Créer les bibliothèques "
                 "(/media/movies, /media/shows, /media/music) et attendre la fin du scan.")

    totals = {"créés": 0, "existants": 0, "repris": 0, "à jour": 0, "introuvables": 0, "erreurs": 0}
    for old in users:
        key = name_key(old["Name"])
        if key in existing:
            uid = existing[key]
            totals["existants"] += 1
            status = "existant, inchangé"
        else:
            try:
                uid = create_user(api, old)
            except RuntimeError as e:
                log(f"  {old['Name']:<14} ERREUR à la création : {e}")
                totals["erreurs"] += 1
                continue
            existing[key] = uid
            totals["créés"] += 1
            status = "créé" + (" (admin)" if old["Policy"].get("IsAdministrator") else "")

        todo = history.get(old["InternalId"], {})
        done = uptodate = missing = errors = 0
        if todo:
            by_path = {i["Path"]: i for i in api.items(uid) if i.get("Path")}
            for path, entry in todo.items():
                item = by_path.get(path)
                if not item:
                    missing += 1
                    continue
                body = plan_update(entry[0], entry, item.get("UserData", {}))
                if not body:
                    uptodate += 1
                    continue
                try:
                    api.call("POST", f"/UserItems/{item['Id']}/UserData", body, userId=uid)
                    done += 1
                except RuntimeError as e:
                    errors += 1
                    if errors <= 3:
                        log(f"    {path} : {e}")
        totals["repris"] += done
        totals["à jour"] += uptodate
        totals["introuvables"] += missing
        totals["erreurs"] += errors
        log(f"  {old['Name']:<14} {status:<20} historique : {done} repris, {uptodate} déjà à jour, "
            f"{missing} introuvables" + (f", {errors} erreurs" if errors else ""))

    log("Bilan : " + ", ".join(f"{v} {k}" for k, v in totals.items()))
    if totals["introuvables"]:
        log("Médias introuvables : copie ou scan de la bibliothèque pas terminé ? "
            "Relancer une fois le scan fini, seuls les manquants seront traités.")
    if totals["erreurs"]:
        sys.exit(1)


def sha512_hash(password):
    """Format de Jellyfin 10.11 : $PBKDF2-SHA512$iterations=210000$<sel>$<hachage>, en hexadécimal majuscule."""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha512", password.encode(), salt, 210000, 64)
    return f"$PBKDF2-SHA512$iterations=210000${salt.hex().upper()}${digest.hex().upper()}"


def run_passwords(args):
    hashes = {name_key(u["Name"]): u["Password"] for u in old_users(args.old) if u["Password"]}
    db = sqlite3.connect(args.db) if not args.check else ro(args.db)
    targets = [(name, hashes[name_key(name)]) for (name,) in db.execute(
        "SELECT Username FROM Users WHERE Password IS NULL OR Password = ''")
        if name_key(name) in hashes]
    if args.check:
        print(len(targets))
        return
    copied, temporary = [], []
    with db:
        for name, pw in targets:
            if not pw.startswith("$PBKDF2-SHA512$"):
                # Ancien format PBKDF2-SHA1 (comptes très anciens) : refusé par Jellyfin 10.11. Un compte
                # sans mot de passe s'ouvrirait sans rien saisir : on pose un mot de passe provisoire.
                clear = "-".join(secrets.token_hex(3) for _ in range(3))
                pw = sha512_hash(clear)
                temporary.append((name, clear))
            else:
                copied.append(name)
            db.execute("UPDATE Users SET Password = ? WHERE Username = ?", (pw, name))
    log(f"Mots de passe repris pour {len(copied)} compte(s)" + (f" : {', '.join(copied)}" if copied else ""))
    for name, clear in temporary:
        log(f"  {name} : ancien mot de passe illisible par Jellyfin 10.11, mot de passe provisoire « {clear} »"
            " (à noter et lui transmettre ; il pourra le changer)")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="phase", required=True)
    a = sub.add_parser("api")
    a.add_argument("--old", required=True)
    a.add_argument("--url", required=True)
    a.add_argument("--api-key", required=True)
    w = sub.add_parser("passwords")
    w.add_argument("--old", required=True)
    w.add_argument("--db", required=True)
    w.add_argument("--check", action="store_true")
    args = p.parse_args()
    run_api(args) if args.phase == "api" else run_passwords(args)


if __name__ == "__main__":
    main()
