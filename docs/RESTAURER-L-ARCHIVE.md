# Restaurer l'archive de Litopia

Comment reprendre, depuis srv-backup, les **fiches** et la **base Postgres** de l'archive, les vérifier sur un PC, puis les
remettre en service. Le reste (disque mort, pool entier) est dans [GUIDE.md](GUIDE.md).

Essai réel : le 29 décembre 2026, avec la sauvegarde du 29 décembre à 4 h 00 (voir [la fin](#lessai-du-29-décembre-2026)).

---

## Ce qui est sauvegardé

| Quoi | Sur srv-main | Sur srv-backup |
|---|---|---|
| Fiches et leur histoire (`depot/`), médias (`medias/`), médias proposés (`attente/`), Discord (`discord/`), skins | `tank/litopia-archive` | `vault/srv-main/tank/litopia-archive` |
| Base Postgres : propositions, messages, traitements ; bientôt commentaires, brouillons et marques | `ssd_tank/litopia-archive-db` | `vault/srv-main/ssd_tank/litopia-archive-db` |

- srv-main prend un snapshot toutes les heures. srv-backup vient les chercher **chaque nuit à 4 h 30**
  ([replication.yml](../ansible/inventory/group_vars/all/replication.yml)) : au pire, un peu plus de 24 heures manquent **sur srv-backup**.
  Si srv-main marche encore, ses propres snapshots (24 heures, puis 30 jours) sont plus récents.
- **Il faut les deux datasets.** Les commentaires et les brouillons ne sont que dans Postgres, les fiches ne sont que dans `depot/`.
- La base est la copie **brute** du dossier de Postgres 16, pas un export SQL. Seul un Postgres 16 sous Linux doit l'ouvrir :
  d'où Docker, et l'image `postgres:16-alpine`, la même que sur le serveur.
- `public/` et `images/` se refont tout seuls au démarrage.

## Ce qu'il ne faut pas faire

- **Ne pas lancer `scripts/restore-from-backup.sh`** pour l'archive. Il arrête Docker, donc tous les services, et ne sait restaurer
  qu'un pool entier recréé vide. Il ne sert qu'après la perte d'un pool.
- Ne pas faire `zfs rollback` sur srv-main pour revenir en arrière : tous les snapshots plus récents seraient perdus.
- Ne jamais copier `prive/` sur un PC : ce sont les jetons.
- Ne pas mettre la copie dans un dépôt git : elle contient des notes privées et des identifiants Discord.

## Ce qu'il faut

- Un accès SSH à `louis@192.168.1.240` (srv-backup), avec `sudo` : le dossier de Postgres n'est lisible que par root. Si `sudo` est
  refusé, c'est Louis qui fait les copies de l'étape 2.
- Sur le PC : Docker Desktop démarré, et le projet LitopiaArchive installé.
- Les commandes sont pour **Git Bash**. Pas PowerShell : il abîme les fichiers binaires qui passent par `>` ou `|`.

---

## 1. La sauvegarde est-elle arrivée ?

```bash
SAUVEGARDE=louis@192.168.1.240
ssh $SAUVEGARDE 'systemctl status syncoid-pull.service --no-pager | head -8; zpool status -x
for d in tank/litopia-archive ssd_tank/litopia-archive-db; do
  zfs list -H -t snapshot -o name,creation -s creation -d 1 vault/srv-main/$d | tail -4
done'
```

Il faut lire `status=0/SUCCESS`, `all pools are healthy`, et des snapshots de la nuit. Sinon, **s'arrêter là** et réparer la réplication :
`ssh $SAUVEGARDE 'journalctl -u syncoid-pull.service -n 50'`.

Choisir le snapshot le plus récent qui porte **le même nom dans les deux listes**. Les deux pools ne sont pas copiés à la même
minute : le dernier de l'un manque souvent à l'autre. L'heure du nom est en UTC.

```bash
SNAP=autosnap_2026-12-29_03:00:17_hourly          # à remplacer
```

## 2. Copier sur le PC, en lecture seule

Un snapshot se lit par le dossier caché `.zfs/snapshot/`, toujours en lecture seule : rien n'est écrit sur le serveur.

```bash
DOSSIER=~/WebstormProjects/litopia/_edition/essais/restauration/2026-12-29     # hors de tout dépôt git
mkdir -p "$DOSSIER" && cd "$DOSSIER"
VAULT=/mnt/vault/srv-main

ssh $SAUVEGARDE "sudo -n tar -C $VAULT/tank/litopia-archive/.zfs/snapshot/$SNAP -cf - depot" > fiches.tar
ssh $SAUVEGARDE "sudo -n tar -C $VAULT/ssd_tank/litopia-archive-db/.zfs/snapshot/$SNAP --numeric-owner -cf - ." > base-brute.tar
ssh $SAUVEGARDE "sudo -n cat $VAULT/tank/litopia-archive/.zfs/snapshot/$SNAP/public/v1/index.json" > index-public.json

tar -xf fiches.tar && rm fiches.tar
```

`depot/` et `index-public.json` (ce que le site montrait à cette heure-là, avec les nombres de fiches) sont maintenant sur le PC.

Les médias (6,4 Go) ne sont pas nécessaires pour vérifier : le PC a les siens. Pour les reprendre aussi, ajouter `medias attente` après
`depot`.

## 3. Ouvrir la base et en faire un fichier SQL

`MSYS_NO_PATHCONV=1` empêche Git Bash de changer les chemins donnés à Docker. Ne pas l'exporter : les commandes de l'étape 4 ont besoin
de ce changement.

```bash
docker volume create archive-restauree
MSYS_NO_PATHCONV=1 docker run --rm -i --network none -v archive-restauree:/donnees postgres:16-alpine \
  sh -c 'tar -xf - -C /donnees && rm -f /donnees/postmaster.pid' < base-brute.tar
MSYS_NO_PATHCONV=1 docker run -d --network none --name archive-restauree -v archive-restauree:/var/lib/postgresql/data postgres:16-alpine
docker logs -f archive-restauree        # attendre « ready to accept connections », puis Ctrl+C
```

Le journal dit « database system was not properly shut down; automatic recovery in progress » : c'est normal. Le snapshot a été pris
pendant que la base tournait, et Postgres rejoue la fin de son journal. Une ligne `PANIC` ou `FATAL` ne l'est pas : prendre un autre snapshot.

```bash
docker exec archive-restauree pg_dump -U litopia_archive -d litopia_archive \
  --inserts --no-owner --no-privileges --encoding=UTF8 > base.sql
grep -c 'PostgreSQL database dump complete' base.sql          # doit dire 1

docker rm -f archive-restauree && docker volume rm archive-restauree && rm base-brute.tar
```

Aucun mot de passe n'est demandé : la commande tourne dans le conteneur, qui n'a pas de réseau.

## 4. Vérifier

Dans le dossier de travail de LitopiaArchive qui contient l'outil (il n'existe pas dans la version 0.12.0 : ne pas revenir à cette version pour lancer la commande). `--avant` donne la version qui est en production :

```bash
npm run repetition -- "$DOSSIER" --avant v0.12.0 --sans-essais
```

L'outil travaille sur une copie. Il contrôle les fiches, démarre l'ancienne version, la version du dossier, puis de nouveau l'ancienne, et
compte tout. Il finit par « RÉPÉTITION RÉUSSIE », ou dit ce qui ne va pas. Elle échoue si une fiche ou une ligne de la base est perdue ou abîmée. À comparer :

- les nombres de fiches de la ligne « Publié » et ceux de `index-public.json` : ils doivent être les mêmes ;
- `git -C "$DOSSIER/depot" log -1` et la `version` de `index-public.json` ;
- les lignes de la table `propositions`, et le nombre que l'on attend.

La même commande, sans `--sans-essais`, sert de **répétition générale avant chaque mise en production**, sur une sauvegarde du jour.

## 5. Remettre en service

> Cette partie **écrit sur srv-main** et n'a pas été essayée sur le serveur. À faire avec Louis, commande par commande.
> Sur le PC, avec une copie de la base, ont été essayés : renommer l'ancienne, en créer une neuve et y charger `base.sql`.

**Une mauvaise modification de fiches** n'a pas besoin d'une sauvegarde : l'annuler depuis l'historique du site.

Pour tout le reste, garder d'abord l'état actuel, même abîmé :

```bash
ssh louis@192.168.1.250
sudo zfs snapshot tank/litopia-archive@avant-restauration
sudo zfs snapshot ssd_tank/litopia-archive-db@avant-restauration
docker stop litopia-atelier litopia-archive-api        # plus personne n'écrit ; le site continue à montrer l'archive
docker stop litopia-archive-postgres-exporter          # les mesures de la base : lui aussi y reste connecté
```

**Les fiches seules.** Mettre le dépôt restauré à côté de l'actuel, depuis le PC, puis échanger les deux sur srv-main :

```bash
# sur le PC
tar -C "$DOSSIER" -cf - depot | ssh louis@192.168.1.250 'mkdir /mnt/tank/litopia-archive/restaure && tar -C /mnt/tank/litopia-archive/restaure -xf -'
# sur srv-main
cd /mnt/tank/litopia-archive
mv depot depot-abime && mv restaure/depot depot && rmdir restaure && chmod 750 depot
```

**La base seule.** Depuis le PC, dans une base neuve à côté de l'ancienne, qui est gardée. Postgres refuse de renommer une base tant que
quelqu'un y est connecté (« is being accessed by other users ») : les trois conteneurs doivent être arrêtés.

```bash
# sur srv-main
docker exec litopia-archive-db psql -U litopia_archive -d postgres -c 'ALTER DATABASE litopia_archive RENAME TO litopia_archive_abimee'
docker exec litopia-archive-db createdb -U litopia_archive litopia_archive
# sur le PC
ssh louis@192.168.1.250 'docker exec -i litopia-archive-db psql -U litopia_archive -d litopia_archive -v ON_ERROR_STOP=1 -1 -q' < base.sql
```

**Les deux**, si elles se sont abîmées ensemble : faire l'un puis l'autre, avec le **même** snapshot. Une proposition terminée cite la version
des fiches qu'elle a produite.

Puis redémarrer, et lire :

```bash
docker start litopia-archive-api && docker logs --tail 30 litopia-archive-api
curl -s https://litopia.fr/api/archive/etat              # « probleme » doit être null, et les nombres ceux d'index-public.json
docker start litopia-atelier litopia-archive-postgres-exporter
```

`depot-abime`, `litopia_archive_abimee` et les deux snapshots `@avant-restauration` ne s'effacent qu'une fois tout vérifié, avec l'accord de Louis.

## 6. Ranger le PC

La copie contient des données privées. Une fois la vérification faite, effacer `$DOSSIER`.

La répétition efface elle-même son dossier de travail, `$DOSSIER/repetition`, même après un Ctrl+C. Mais si elle a été tuée de force (PC éteint,
fenêtre fermée), il reste, avec **un lien vers les paquets de LitopiaArchive**. Effacer le dossier d'un coup pourrait vider ces paquets : retirer
d'abord le lien, seul.

```bash
ls -d "$DOSSIER"/repetition/avant/node_modules 2>/dev/null && rm "$DOSSIER/repetition/avant/node_modules"      # sans -r, sans / à la fin
rm -rf "$DOSSIER"
```

---

## L'essai du 29 décembre 2026

- **Réplication** : la copie de la nuit est arrivée. Lancée à 4 h 31, terminée sans erreur à 5 h 26. Pool `vault` sain, 65 % plein.
- **Snapshot restauré** : `autosnap_2026-12-29_03:00:17_hourly` (4 h 00 à l'heure de Paris), le plus récent commun aux deux datasets.
  Il avait 11 heures au moment de l'essai.
- **Fiches** : version `735b65e1` du 28 décembre, 36 versions dans l'histoire, 4 728 fiches, aucun défaut.
- **Publié par la v0.12.0 sur la copie** : 612 événements, 1 652 lieux, 41 groupes, 210 joueurs, 73 routes, 2 045 médias, 14 saisons.
  Ce sont les nombres exacts que le site publiait dans le même snapshot.
- **Base** : 13 propositions (12 terminées, 1 échouée), 5 messages, 15 traitements, 84 lignes de journal, 4 migrations. Les versions des fiches
  signées par une proposition renvoient toutes à une proposition terminée de la base : les deux copies vont ensemble.
- **Médias** : les 2 050 fichiers cités par les fiches sont tous dans la sauvegarde. Leur contenu n'a pas été recopié ni relu.
- **Durée** : moins d'une minute pour les copies, 4 minutes et demie pour la répétition.
