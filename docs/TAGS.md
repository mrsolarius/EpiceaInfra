# Tags de déploiement

Un **tag** limite un déploiement aux rôles qui le portent. C'est utile pour redéployer un seul service, par exemple après une mise à jour Renovate, sans rejouer tout le playbook.

```bash
make deploy TAGS=immich                # srv-main : Immich seulement
make deploy-backup TAGS=monitoring     # srv-backup : métriques matérielles seulement
make deploy TAGS=proxy,monitoring      # plusieurs tags : séparés par une virgule
```

Sans `TAGS`, tout le playbook est joué. Les mêmes `TAGS=` marchent sur le banc de simulation : `make sim-deploy TAGS=…` et `make sim-deploy-backup TAGS=…`.

---

## srv-main : `make deploy` ([site.yml](../ansible/playbooks/site.yml))

### Tags de groupe

| Tag | Ce qui est déployé |
|---|---|
| `base` | Le socle du serveur : `common`, `zfs`, `hardware_metrics`, `docker`, `storage` |
| `services` | Tout ce qui tourne dans Docker : `proxy`, `monitoring`, `redis` et toutes les applications |
| `storage` | `zfs` + `storage` (pools, datasets, dossiers) |
| `database` | `redis` |

### Tags par rôle

| Tag | Rôle(s) | Contenu |
|---|---|---|
| `common` | common | Paquets, pare-feu, fail2ban |
| `zfs` | zfs | Pools, datasets, snapshots automatiques |
| `hardware` | hardware_metrics | Script de métriques disques / ZFS (node_exporter) |
| `docker` | docker | Installation de Docker |
| `proxy` | proxy | Traefik |
| `monitoring` | hardware_metrics **+** monitoring | Prometheus, Grafana (dashboards), Loki, Alertmanager, et les métriques matérielles |
| `redis` | redis | Redis partagé |
| `nextcloud` | apps/nextcloud | Nextcloud |
| `immich` | apps/immich | Immich (serveur + ML) |
| `jellyfin` | apps/jellyfin | Jellyfin |
| `seedbox` | apps/seedbox | Seedbox |
| `litopia` | apps/litopia | Litopia |
| `litopia_archive` | apps/litopia_archive | Fiches et médias de l'archive de Litopia (nginx, et API d'édition) |
| `litopia_maps` | apps/litopia_maps | Cartes BlueMap des mondes archivés de Litopia (serveur de tuiles ; le rendu se lance avec `make maps-render`) |
| `backpaking` | apps/backpaking | Backpaking |
| `amp` | amp | Serveurs de jeu AMP (natif, hors Docker) |

Un service absent de `enabled_services` (dans `group_vars/production.yml`) reste ignoré, même si son tag est demandé.

---

## srv-backup : `make deploy-backup` ([backup.yml](../ansible/playbooks/backup.yml))

| Tag | Ce qui est déployé |
|---|---|
| `zfs` | Pools ZFS de srv-backup |
| `backup` | Toute la réplication : serveur syncoid sur srv-backup, utilisateur d'envoi et droits ZFS sur srv-main, puis activation du timer |
| `hardware` | Métriques matérielles de srv-backup |
| `monitoring` | Même chose que `hardware` (srv-backup n'a pas de stack de monitoring : ses métriques sont lues par celle de srv-main) |

`TAGS` se combine avec `LIMIT` : `make deploy-backup LIMIT=backup TAGS=zfs`.

---

## Bon à savoir

- **Afficher les tags réellement définis**, sans rien déployer :
  ```bash
  bash scripts/ansible.sh ansible-playbook -i ansible/inventory/hosts.yml --list-tags ansible/playbooks/site.yml
  bash scripts/ansible.sh ansible-playbook -i ansible/inventory/hosts.yml --list-tags ansible/playbooks/backup.yml
  ```
  Pour voir les tâches qu'un tag lancerait, remplacer `--list-tags` par `--list-tasks --tags <tag>`.
- **Les tâches sans tag sont sautées** dès qu'on passe `TAGS`. Dans site.yml, cela ne concerne que la vérification de l'OS au début et le résumé des URL à la fin.
- **Les tags ne gèrent pas les dépendances.** `TAGS=immich` suppose que Docker, Traefik, Redis et les pools existent déjà. Sur un serveur neuf, faire d'abord un déploiement complet (ou `TAGS=base` puis `TAGS=services`).
- **Le dashboard Grafana** (`ansible/roles/monitoring/files/dashboards/`) est déployé par `make deploy TAGS=monitoring`, même quand il affiche les disques de srv-backup.
- **Ajouter un service** : lui donner dans site.yml son propre tag et le tag `services` (voir [GUIDE.md §6](GUIDE.md#6-ajouter-un-nouveau-service)), puis compléter le tableau ci-dessus.
