# Documentation technique - EpiceaInfra

Référence technique du dépôt. Pour l'utilisation au quotidien (déployer, restaurer, ajouter un service), voir le [guide](docs/GUIDE.md). Pour tester, voir le [banc de simulation](scripts/simulation/README.md).

---

## Matériel

| Serveur | CPU / RAM | Disques | Rôle |
|---------|-----------|---------|------|
| **srv-main** | Intel Xeon E3-1275 v6 (Quick Sync), 64 Go DDR4 non-ECC (4 x 16 Go G.Skill Aegis, 2133 MHz CL15) | NVMe Sabrent Rocket 4.0 1 To (OS) · SSD Crucial MX500 1 To (`ssd_tank`) · SSD Samsung 850 PRO 256 Go (`scratch`) · 8 x HDD Seagate ST4000NM000A 4 To (`tank`, RAIDZ2) | Services Docker + données |
| **srv-backup** | Intel Core i7-6800K, 16 Go DDR4 (Corsair Dominator Platinum, 3000 MHz) | NVMe Crucial E100 480 Go (OS) · 2 x HDD Seagate ST26000NM000C 26 To (`vault`, miroir) | Réception des snapshots ZFS |

Carte mère de srv-main : ASUS P10S-M WS (micro-ATX, chipset C236). Ses 10 ports SATA sont tous occupés : 8 ports Intel et 2 ports d'un contrôleur ASMedia ASM1062. Son unique slot M.2 est pris par le NVMe système. Pour ajouter un disque, il faut une carte SATA ou un adaptateur NVMe en PCIe.

Boîtier de srv-main : Antec, ventirad be quiet! et ventilateurs Noctua. Les 8 disques de `tank` sont dans des baies étiquetées DATA 1 à 8.

Carte mère de srv-backup : ASUS X99-A II (ATX, 8 slots RAM, sans sortie vidéo intégrée). Le i7-6800K n'a pas de GPU intégré.

Pas de carte graphique : Jellyfin et Immich utilisent Quick Sync, l'accélération vidéo intégrée au Xeon. Pas de hotswap : un disque se change serveur éteint.

---

## Organisation du dépôt

```
ansible/
├── inventory/
│   ├── hosts.yml              IPs de srv-main (groupe production) et srv-backup (groupe backup)
│   ├── simulation.yml         Inventaire du banc, généré par setup-sim.sh (non versionné)
│   └── group_vars/            Chargés seuls par Ansible selon le groupe de chaque serveur
│       ├── all/common.yml     Chemins de stockage (objet storage), réseaux Docker
│       ├── all/versions.yml   Versions des images Docker
│       ├── all/replication.yml  Réplication srv-main -> srv-backup (lue par les deux)
│       ├── production.yml     srv-main : domaines, services, pools ZFS, monitoring
│       ├── backup.yml         srv-backup : pool vault, rétention
│       └── simulation.yml     Surcharges du banc (groupe prioritaire de simulation.yml)
├── playbooks/
│   ├── site.yml               srv-main (make deploy)
│   └── backup.yml             srv-backup + droits de réplication sur srv-main (make deploy-backup)
├── roles/                     Voir « Rôles » ci-dessous
└── secrets/vault.yml.example  Liste exacte des secrets attendus
scripts/
├── ansible.sh                 Lanceur des commandes Ansible du Makefile (relance dans WSL sous Windows)
├── bootstrap.sh               Installe Ansible sur une machine Ubuntu
├── restore-from-backup.sh     Restaure un pool de srv-main depuis srv-backup
└── simulation/                Banc de test (VMs Multipass)
```

Ordre de priorité : `all/`, puis le groupe du serveur (`production.yml` ou `backup.yml`), puis `simulation.yml` sur le banc (`ansible_group_priority`), puis les variables d'hôte de l'inventaire (IPs de la simulation). Seuls les secrets passent par `vars_files` dans `site.yml`.

---

## Stockage

| Variable | Chemin | Support | Contenu | Sauvegardé |
|----------|--------|---------|---------|------------|
| `drive_nvme_path` | `/opt/epicea` | NVMe (ext4, OS) | Compose, configs, monitoring | Copie quotidienne dans `tank` |
| `drive_ssd_path` | `/mnt/ssd_tank` | Pool `ssd_tank` | PostgreSQL, Redis | ✅ |
| `drive_scratch_path` | `/mnt/scratch` | Pool `scratch` | Caches Jellyfin et Immich ML | ❌ |
| `drive_bulk_path` | `/mnt/tank` | Pool `tank` (RAIDZ2) | Médias, photos, Nextcloud, `backups/` | ✅ |

Les chemins des services sont centralisés dans l'objet `storage` de `common.yml` (`storage.databases.*`, `storage.media.*`, `storage.cache.*`).

**Datasets** (`zfs_datasets` dans `production.yml`) :
- un dataset par base de données, avec `recordsize` 16K adapté aux pages PostgreSQL ;
- `recordsize` 1M pour les médias ;
- `sync=disabled` pour les caches ;
- `tank/cloud` appartient à `www-data` (UID 33).

---

## Rôles

`site.yml` les applique dans cet ordre (le rôle `zfs` passe avant `docker`, voir plus bas) :

| Rôle | Ce qu'il fait |
|------|---------------|
| `common` | Mise à jour système, paquets de base, fuseau horaire, node exporter, UFW (SSH/HTTP/HTTPS, node exporter limité au LAN et à Docker, `ufw_additional_rules`), fail2ban |
| `zfs` | Pools, datasets, limite ARC, snapshots sanoid, import des pools au démarrage, garde-fou Docker, rapport de démarrage |
| `docker` | Docker CE (dépôt officiel), rotation des logs, réseaux `traefik-proxy` et `monitoring` |
| `storage` | Arborescence des dossiers, copie quotidienne de `/opt/epicea` vers `tank/backups/epicea-configs` |
| `proxy` | Traefik : HTTP redirigé vers HTTPS, Let's Encrypt (HTTP challenge), dashboard protégé par `traefik_auth`, accès Docker via un socket proxy en lecture seule |
| `monitoring` | Prometheus, Alertmanager (Discord), Grafana (dashboards provisionnés), Loki + Promtail (lit directement les fichiers de logs Docker, pas l'API), cAdvisor, redis-exporter |
| `redis` | Redis partagé : AOF, `maxmemory 400mb`, `noeviction` (requis par la file de tâches d'Immich) |
| `apps/*` | Nextcloud, Immich, Jellyfin, Seedbox (qBittorrent derrière ProtonVPN, mot de passe unique `seedbox_auth` via Traefik), Litopia, Litopia Maps et Litopia Archive (détails plus bas), Backpaking, activés via `enabled_services` |
| `app_stack` | Rôle partagé des applications : dossier, base PostgreSQL, fichiers générés, `docker compose up` |
| `amp` | Serveurs de jeu AMP (CubeCoders), installés en natif (non dockerisable) : dépôt CubeCoders, Java Temurin, services systemd, `/home/amp` sur `ssd_tank/amp`. MySQL des plugins dans Docker (`127.0.0.1:3306`). Panneau et Bluemap publiés par Traefik (`amp_web_routes`). AMP ouvre lui-même les ports de jeu dans UFW. |
| `backup_server` | srv-backup : socle système, réplication syncoid en mode pull (`tasks/source.yml` s'exécute sur srv-main) |

Chaque application délègue son déploiement au rôle partagé **`app_stack`** (`import_role`), en lui déclarant `app_name`, ses fichiers (`app_files`), sa base (`app_database`) et ses images privées (`app_ghcr_login`). `app_stack` :
1. crée le dossier `/opt/epicea/docker/<app>/` et, si besoin, celui de la base ;
2. génère les fichiers depuis les modèles du rôle de l'application ;
3. lance `docker compose up` et attend la bonne santé des conteneurs (`wait: true`).

Le rôle de l'application ne garde que ce qui lui est propre : détection de Quick Sync (Jellyfin, Immich), configuration `occ` (Nextcloud), dossier des uploads (Backpaking).

Les applications avec une base de données ont leur propre PostgreSQL et un postgres-exporter, écrits une seule fois dans les macros `app_stack/templates/postgres.j2` (`pg.database`, `pg.exporter`).

### `apps/litopia_archive` en détail

Les données de l'archive de Litopia (saisons, événements, lieux, joueurs…) et ses photos, vidéos et sons, sous `https://litopia.fr/api/archive`. Le dépôt `LitopiaArchive` n'a que le code : fiches et médias ne sont que dans ce dataset.

- **Dossier :** `tank/litopia-archive` : `depot/` (dépôt git des fiches), `medias/` (tous les originaux), `public/` (ce qui est publié ; les médias y sont des liens physiques, d'où un seul dataset), `prive/` (empreintes des jetons, clé GitHub).
- **Public :** nginx ne voit que `public/`. C'est l'API, jamais nginx, qui décide de ce qui y entre (contenus sensibles et notes internes exclus).
- **Propositions :** les joueurs proposent, un relecteur trie, un agent applique. Ces échanges sont dans PostgreSQL (`litopia-archive-db`, dataset `ssd_tank/litopia-archive-db`), suivi dans le tableau PostgreSQL comme les autres bases ; les médias pas encore acceptés sont dans `attente/`. Les fiches, elles, restent dans git.
- **Atelier (agents IA) :** le conteneur `litopia-atelier` traite les propositions acceptées, une à la fois, avec Claude. L'agent n'a ni terminal, ni fichiers, ni Internet, seulement des outils de lecture servis par l'atelier (fiches, Discord, images, et les mondes Minecraft avec leurs cartes, montés en lecture seule) ; il ne voit ni les jetons ni les salons Discord du staff. Plafonds : `litopia_archive_budget_*` (3 $ par proposition, 10 $ par jour, 100 $ par mois), tenus par l'API. Il démarre quand le vault a `litopia_archive_atelier_token` et `litopia_archive_anthropic_key`.
- **Édition :** l'API (NestJS) tourne à côté. Son image est construite, essayée et publiée sur GHCR par GitHub Actions à chaque tag `v*` de LitopiaArchive ; la version déployée est `docker_versions.litopia_archive.api`.
- **Premier envoi :** `make deploy TAGS=zfs`, `make deploy TAGS=litopia_archive` (prépare les dossiers, sans rien démarrer), `bash scripts/litopia-archive/push.sh` depuis le PC, puis `make deploy TAGS=litopia_archive,monitoring`.
- **Suivi :** tableau de bord Grafana « Archive de Litopia » (état, contenu, modifications par auteur, trafic, journal) et alertes Discord (`litopia-archive-alerts.yml`). Prometheus lit `litopia-archive-api:8080/metrics` par le réseau `monitoring` ; nginx ne relaie pas cette adresse. Le journal est en JSON : le panneau se filtre par auteur, par identifiant de requête et par gravité.
- **Jetons :** `docker exec litopia-archive-api node dist/outils/jeton.js creer "<nom>" <rôle>` (`lecture`, `joueur`, `relecteur`, `agent`, `edition`, `administrateur` ; ou `retirer`, `lister`).
- **Copie GitHub :** facultative. Avec `litopia_archive_git_remote` (un dépôt privé réservé aux fiches) et `litopia_archive_git_key` dans le vault (clé de déploiement avec écriture), l'API pousse chaque modification et reprend les commits faits ailleurs.
- **Adresse :** `/data.json`, `/v1/…` sont servis par nginx ; tout le reste (`/etat`, `/fiches/…`, `/docs`) va à l'API.

### `apps/litopia_maps` en détail

Cartes [BlueMap](https://bluemap.bluecolored.de/) des mondes archivés de Litopia, servies comme une API en lecture seule, sans l'interface web de BlueMap.

- **Saisons :** chaque saison a un identifiant normé, listé dans `litopia_maps_seasons` (defaults du rôle) : `litopia-s<N>` pour une saison numérotée, `litopia-<nom>` pour une saison à nom (`litopia-bettermc`), `litopia-crea-<AAAA>-<AAAA>` pour un monde créatif.
  - Tout s'en déduit : le monde est dans `tank/litopia-worlds/<saison>` (déposé depuis le PC par `scripts/litopia-maps/push-worlds.sh`), et il y a une carte par dimension, nommée `<saison>_<dimension>` avec des `_` (`litopia_s7_overworld`), BlueMap n'acceptant pas les `-`.
  - `litopia-bettermc` est le monde longtemps archivé sous le nom « Saison 5 » (`LitopiaS5.zip`). Le monde de la vraie saison 5 n'est pas dans l'archive.
- **Rendu :** `make maps-render` démarre `litopia-maps-render.service`, qui lance BlueMap CLI dans un conteneur, une carte après l'autre.
  - `MAPS=litopia-s7,litopia-s4` limite le rendu à ces saisons (ou cartes), dans l'ordre donné.
  - Par défaut, BlueMap ne refait que les chunks modifiés : un rendu interrompu reprend en relançant la commande, mais un changement de réglage, de mods ou de version ne touche pas les cartes déjà rendues. `FORCE=litopia-s4` rend ces saisons de nouveau en entier.
  - Il tourne en faible priorité CPU (`litopia_maps_render_*`) pour laisser la place aux serveurs de jeu.
  - Un message Discord annonce la fin de chaque lancement.
- **Collisions :** après chaque carte, le conteneur `litopia-maps-collisions` en tire les collisions des blocs pour le jeu LitopiaElytra, dans `tank/litopia-maps/web/maps/<carte>/collisions/` (un fichier par carré de 256 blocs, et `index.json` écrit en dernier). nginx les sert avec les tuiles.
  - Seuls les carrés dont une tuile a changé sont refaits. Un échec n'empêche pas la carte d'être servie : le jeu calcule alors ses collisions depuis les tuiles.
  - Le calcul est lancé par le script de rendu après chaque carte. `litopia-maps-collisions.service` repasse sur toutes les cartes à la fin de chaque rendu, réussi ou non, et à chaque déploiement du rôle (`make maps-collisions` fait ce déploiement seul). Les cartes au rendu inachevé sont laissées pour le passage suivant, les Nethers coupés sont ignorés.
  - L'image vient du dépôt LitopiaElytra (dossier `collisions/`, tag `collisions-v*`) ; sa version est `docker_versions.litopia_maps.collisions`.
- **Réglages de rendu** (`vars/main.yml` et defaults) : toutes les grottes sont rendues, y compris en surface (des saisons entières se sont jouées sous terre), et les chunks sans lumière calculée sont rendus quand même (sans cela, les zones seulement traversées restent vides).
- **Plafond du Nether :** une carte du Nether est rendue sans son plafond (`litopia_maps_nether_roof`, y 90 à 127), sinon on ne verrait que du bedrock d'en haut. La saison 6, dont le Nether fait 192 blocs de haut, a sa propre coupe (`nether_roof`, y 154 à 191). Les bases et chemins creusés dans cette tranche se retrouvent par deux autres cartes, données dans le champ `roof` de l'index :
  - `<saison>_nether_complet` (`full`) : le même Nether sans coupe, rendu par BlueMap comme une carte de plus ;
  - `<saison>_nether_bati` (`built`) : la carte coupée, plus ce qui est construit dans le plafond, sans la roche. BlueMap ne sait pas trier par type de bloc : ces tuiles sont calculées à part et déposées, déjà fusionnées avec la tuile d'origine, dans `tank/litopia-maps/web/roof/<saison>_nether/tiles/0/x.../z....prbm.gz`. nginx sert la tuile d'origine là où il n'y en a pas. Elles sont à refaire si la carte du Nether est rendue de nouveau.
- **Saisons moddées :** les mods (`.jar`) déposés dans `tank/litopia-maps/mods/<saison>/` donnent à BlueMap les modèles et textures des blocs ajoutés. Ils ne sont jamais exécutés. Le modpack joué est noté dans le champ `modpack` de la saison.
- **Tuiles :** `tank/litopia-maps/web/maps/<carte>/`. Elles sont sauvegardées comme le reste de `tank`, bien qu'on puisse les recalculer (en plusieurs jours pour la saison 6).
- **Publication :** nginx (`litopia-maps`) derrière Traefik, sous `https://bluemap.litopia.fr/archive/`. Le reste du domaine reste à la carte live d'AMP. `/archive/index.json` liste les cartes ; les sites autorisés à les lire depuis un navigateur sont dans `litopia_maps_cors_origins`.
- **Suivi :** tableau de bord Grafana « Cartes de Litopia (rendu BlueMap) » : carte en cours et avancement, état de chaque carte, taille des tuiles, ressources et journal du conteneur.
  - Les métriques viennent de `/usr/local/sbin/litopia-maps-metrics`, lancé chaque minute (collecteur textfile du node exporter). Il lit le journal d'événements du script de rendu (`render-events.log`) et les dernières lignes de BlueMap.
  - En ligne de commande : `journalctl -fu litopia-maps-render`.
- **Version de BlueMap :** fixée à la main dans `versions.yml`. Les cartes déjà rendues gardent le rendu de l'ancienne version tant qu'on ne les force pas.

### `zfs` en détail

| Variable | Rôle | srv-main |
|----------|------|----------|
| `zfs_pools` | Pools : `name`, `vdev_type`, `mountpoint`, `disks` (chemins `/dev/disk/by-id`) | tank, ssd_tank, scratch |
| `zfs_datasets` | Datasets : `name`, `properties`, `owner`, `group` | voir `production.yml` |
| `zfs_allow_pool_creation` | Autorise la création des pools absents (**efface les disques**). Make : `ZFS_CREATE=1` | `false` |
| `zfs_arc_max_bytes` | Limite de l'ARC | 12 Gio (RAM laissée aux serveurs de jeu) |
| `sanoid_templates` / `sanoid_datasets` | Rétention des snapshots | 24 h / 30 j / 6 mois |
| `zfs_guard_docker` | Docker ne démarre que si tous les datasets sont montés | `true` |
| `zfs_boot_report` | Rapport Discord à chaque démarrage | `true` |

Sécurités au démarrage :
- **`zfs-import-expected.service`** importe les pools attendus absents du cache ZFS : un disque débranché lors d'un démarrage précédent, ou un système réinstallé sur des disques existants. Le rôle l'utilise aussi avant de conclure qu'un pool manque.
- **Garde-fou Docker** : `ExecStartPre=/usr/local/sbin/zfs-check-mounts`. Sans lui, un pool absent ferait écrire les conteneurs sur le disque système. C'est pour cela que `zfs` passe avant `docker`.
- **`boot-report.service`** envoie directement sur le webhook Discord l'état des pools (avec la progression d'une reconstruction) et des conteneurs, en ✅ RÉTABLI, ⚠️ WARNING ou 🚨 CRITIQUE. Il ne dépend pas de Docker : il prévient même quand le monitoring est arrêté.
- Le scrub mensuel est planifié par le paquet Ubuntu (`/etc/cron.d/zfsutils-linux`).

`zpool create` est lancé sans `-f` : il refuse un disque qui porte déjà un système de fichiers ou un ancien pool.

---

## Sauvegarde et réplication

```
toutes les heures   sanoid : snapshot atomique de tank et ssd_tank (recursive = zfs)
3h00                rsync de /opt/epicea vers tank/backups/epicea-configs
4h30                srv-backup : syncoid tire les snapshots (syncoid-pull.timer)
```

- **Mode pull :** srv-backup se connecte à srv-main avec l'utilisateur `syncoid`.
  - Cet utilisateur n'a que les droits ZFS `send,hold,release`.
  - Sa clé n'est acceptée que depuis l'IP de srv-backup.
  - Un srv-main compromis ne peut donc pas atteindre les sauvegardes.
- **Seuls les datasets enfants sont répliqués** (`--skip-parent`). Les racines de pools ne contiennent pas de données, et cela permet à la réplication de reprendre après une restauration.
- **Côté srv-backup :** réception dans `vault/srv-main/<pool>/<dataset>`.
  - Les copies sont en lecture seule (`readonly` hérité).
  - Elles sont consultables dans `/mnt/vault/srv-main/`.
  - La rétention est plus longue : 48 h, 90 j, 12 mois, 1 an.
- **Métriques :** `syncoid_last_success_timestamp_seconds` et `syncoid_last_run_status`, exposées par le collecteur textfile du node exporter.
- **Capacité :** `vault` (~23,6 Tio) reçoit `tank` (~21 Tio utiles). La marge pour l'historique diminue à mesure que `tank` se remplit.

Restauration : voir le [guide, §5](docs/GUIDE.md#5-restaurer-une-sauvegarde) et `scripts/restore-from-backup.sh`.

---

## Monitoring et alertes

- **Collecte :** Prometheus scrape Traefik, cAdvisor, les postgres-exporters, redis-exporter, Grafana, le node exporter de srv-main et ceux listés dans `monitoring_extra_node_targets` (srv-backup).
- **Envoi des alertes :** Alertmanager les envoie sur Discord. Son état est en mémoire (tmpfs) : une alerte résolue pendant un redémarrage ne bloque pas la suivante.

| Fichier de règles | Règles | Dont critiques |
|-------------------|--------|----------------|
| `postgres-alerts.yml` | 13 | 1 |
| `redis-alerts.yml` | 16 | 2 |
| `container-alerts.yml` | 8 | 2 |
| `zfs-alerts.yml` (pool dégradé, réplication en retard ou en échec) | 3 | 2 |
| `amp-alerts.yml` (port de jeu fermé, instance arrêtée, supervision interrompue) | 3 | 1 |

**Serveurs de jeu (AMP) :**
- **Collecteur :** `/usr/local/sbin/amp-metrics` (rôle `amp`) relit à chaque passage `instances.json` et la configuration de chaque instance. Une nouvelle instance est donc suivie sans rien configurer.
- **Fréquence :** l'état, les ports et le CPU/RAM par processus (java, steamcmd, serveurs Steam, AMP) sont relus chaque minute ; la taille des instances et de leurs sauvegardes, toutes les 15 min.
- **Lecture :** les métriques passent par le collecteur textfile du node exporter. Tableau de bord : « Serveurs de jeu (AMP) ».
- **Alertes sur les ports :** seuls les ports de jeu en déclenchent. Les ports ajoutés à la main dans AMP (Dynmap, chat vocal) sont affichés sans alerte.
- **Arrêt volontaire :** arrêter un serveur depuis le panneau déclenche aussi `AmpGamePortDown`, car AMP n'expose pas son état sans compte d'API.
- **Tests des règles :** `amp-alerts.test.yml`, avec `promtool test rules`.

Les fichiers de règles, dans `ansible/roles/monitoring/files/`, font foi.

---

## Sécurité

- **UFW :**
  - ouvert : SSH, HTTP, HTTPS ;
  - node exporter (9100) : LAN et réseaux Docker uniquement ;
  - tout le reste est fermé, sauf depuis le LAN (`ufw_additional_rules`).
- **Ports publiés :**
  - seuls 80/443 (Traefik) et 7359/udp (découverte Jellyfin) ;
  - bases de données, Redis et API Traefik ne sont joignables que par les réseaux Docker.
- **Traefik :**
  - dashboard uniquement en HTTPS, derrière une authentification basique (`traefik_auth`) ;
  - accès à Docker via `docker-socket-proxy`, jamais au socket directement.
- **Secrets :** chiffrés dans `ansible/secrets/vault.yml` (Ansible Vault). La liste des clés attendues est dans `vault.yml.example`.
  - Mot de passe du vault : lu dans `ansible/.vault_pass` (non versionné) s'il existe, sinon demandé à chaque commande. La simulation exige ce fichier quand le vault est chiffré.
  - `vault.yml` est versionné **chiffré**. Le hook `.githooks/pre-commit` (activé par `make init`) refuse un commit où il serait en clair, et la CI le vérifie aussi.
  - Mots de passe générés : 32 caractères alphanumériques. Pas de `@ : / #`, qui casseraient les URL de connexion PostgreSQL des exporters.

---

## CI

`.github/workflows/ci.yml` exécute `ansible-lint` puis `ansible-playbook --syntax-check` sur les deux playbooks. Renovate (`renovate.json`, app GitHub Mend Renovate) ouvre chaque lundi les PR de mise à jour des GitHub Actions et des images Docker de `ansible/inventory/group_vars/all/versions.yml`. Seules les versions précédées d'un commentaire `# renovate: datasource=docker depName=<image>` sont suivies. Le serveur et le ML d'Immich sont regroupés dans une seule PR, comme la stack de monitoring. Les montées majeures de PostgreSQL, MySQL et Redis sont ignorées (migration manuelle), et celles de Nextcloud attendent une validation dans le *Dependency Dashboard*. Une fois la PR mergée, le déploiement reste manuel : `make deploy TAGS=<rôle>`.

Les tests fonctionnels se font sur le banc de simulation : `make sim-all`, `make sim-test-restore` et `make sim-test-migration`.
