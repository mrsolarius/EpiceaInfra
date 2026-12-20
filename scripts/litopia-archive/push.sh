#!/bin/bash
# ========================================
# Envoie l'archive de Litopia du PC vers srv-main (tank/litopia-archive)
# ========================================
# Usage : bash scripts/litopia-archive/push.sh [--essai]
#
# - les médias (stockage/medias) : rsync, qui reprend une copie interrompue. La partie publique n'est
#   pas envoyée : l'API la refait sur le serveur ;
# - l'historique Discord, que seuls les agents de l'atelier lisent ;
# - les fiches et leur historique (stockage/depot, un dépôt à part du code) : git push vers le dépôt du serveur, qui met ses fichiers à jour.
#   Refusé si le serveur a des commits que le PC n'a pas : les reprendre d'abord avec git pull.
# À faire une fois, puis seulement si de nouveaux médias sont ajoutés sur le PC.
#
# Surcharges : LITOPIA_ARCHIVE_PROJET (dossier LitopiaArchive), LITOPIA_ARCHIVE_HOTE, LITOPIA_ARCHIVE_DEST.
set -euo pipefail

# rsync n'existe pas sous Git Bash : relance dans WSL, comme scripts/ansible.sh
case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*)
    command -v wsl.exe >/dev/null || { echo "rsync demande WSL (wsl --install)" >&2; exit 1; }
    ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
    MSYS_NO_PATHCONV=1 exec wsl.exe --cd "$(cygpath -w "$ROOT")" -e bash scripts/litopia-archive/push.sh "$@"
    ;;
esac

PROJET="${LITOPIA_ARCHIVE_PROJET:-/mnt/c/Users/Louis/WebstormProjects/litopia/LitopiaArchive}"
HOTE="${LITOPIA_ARCHIVE_HOTE:-louis@192.168.1.250}"
DEST="${LITOPIA_ARCHIVE_DEST:-/mnt/tank/litopia-archive}"
essai=()
[[ "${1:-}" == --essai ]] && essai=(--dry-run)

[[ -d "$PROJET/stockage/medias" ]] || { echo "ERREUR : pas de médias dans $PROJET/stockage (npm run importer -- --medias)" >&2; exit 1; }
[[ -d "$PROJET/stockage/depot/.git" ]] || { echo "ERREUR : pas de fiches dans $PROJET/stockage/depot" >&2; exit 1; }
git() { command git -c safe.directory='*' -C "$PROJET/stockage/depot" "$@"; }
[[ -z "$(git status --porcelain -- donnees)" ]] || { echo "ERREUR : des fiches ne sont pas commitées dans $PROJET/stockage/depot" >&2; exit 1; }
# Sans le dataset, la copie remplirait la racine de tank
ssh "$HOTE" "mountpoint -q '$DEST'" || { echo "ERREUR : $DEST n'est pas monté sur $HOTE (make deploy TAGS=zfs, puis TAGS=litopia_archive)" >&2; exit 1; }

echo "=== Médias -> $HOTE:$DEST/medias"
# --omit-dir-times, --no-perms : le PC (NTFS) n'a pas de vrais droits à recopier
rsync -rlt --no-perms --omit-dir-times --chmod=D755,F644 --partial --info=progress2 --human-readable \
  "${essai[@]}" "$PROJET/stockage/medias" "$HOTE:$DEST/"

DISCORD="${LITOPIA_ARCHIVE_DISCORD:-$PROJET/../LitopiaBack/exports/discord-history}"
if [[ -d "$DISCORD" ]]; then
  echo "=== Historique Discord -> $HOTE:$DEST/discord"
  rsync -rlt --no-perms --omit-dir-times --chmod=D755,F644 --delete --human-readable \
    "${essai[@]}" "$DISCORD/" "$HOTE:$DEST/discord/"
fi

echo "=== Fiches"
ssh "$HOTE" "cd '$DEST/depot' && { [ -d .git ] || git init -q -b main; } && git config receive.denyCurrentBranch updateInstead && git config core.autocrlf false"
git push "${essai[@]}" "ssh://$HOTE$DEST/depot" HEAD:refs/heads/main
echo "=== Terminé. Première fois : make deploy TAGS=litopia_archive,monitoring"
