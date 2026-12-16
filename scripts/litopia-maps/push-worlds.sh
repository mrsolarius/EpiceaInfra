#!/bin/bash
# ========================================
# Envoie les mondes archivés de Litopia du PC vers srv-main (tank/litopia-worlds)
# ========================================
# Usage : bash scripts/litopia-maps/push-worlds.sh litopia-s7 [litopia-s8 ...]   ou   all
#
# Chaque monde (le dossier qui contient level.dat) est copié dans
# /mnt/tank/litopia-worlds/<saison>, là où le rôle apps/litopia_maps le lit pour le rendu.
# Les identifiants de saison sont ceux de litopia_maps_seasons (defaults du rôle).
# rsync reprend une copie interrompue et ne renvoie que ce qui a changé ; rien n'est
# supprimé sur le serveur.
#
# Surcharges : LITOPIA_ARCHIVE (dossier des mondes sur le PC), LITOPIA_DEST (cible rsync).
set -euo pipefail

# rsync n'existe pas sous Git Bash : relance dans WSL, comme scripts/ansible.sh
case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*)
    command -v wsl.exe >/dev/null || { echo "rsync demande WSL (wsl --install)" >&2; exit 1; }
    ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
    MSYS_NO_PATHCONV=1 exec wsl.exe --cd "$(cygpath -w "$ROOT")" -e bash scripts/litopia-maps/push-worlds.sh "$@"
    ;;
esac

ARCHIVE="${LITOPIA_ARCHIVE:-/mnt/e/Litopia-all-maps/Backup_Minecraft_Archive}"
DEST="${LITOPIA_DEST:-louis@192.168.1.250:/mnt/tank/litopia-worlds}"

# <saison> -> dossier du monde dans l'archive du PC
declare -A WORLDS=(
  # Pas de litopia-s2 : le monde du serveur a été réparé puis converti sur place (voir
  # reparer-monde-1.12.py). Celui du disque (Biome_Bundle) a perdu les trois quarts de son terrain.
  [litopia-corona]="LitopiaSCorona/world"
  [litopia-s3]="LitopiaS3/LitopiaS3"
  [litopia-s4]="LitopiaS4/LitopiaS4"
  # Le dossier s'appelle LitopiaS5 mais contient le monde de la saison Better Minecraft
  [litopia-bettermc]="LitopiaS5/Litopia Saison 5.1/world"
  [litopia-s6]="LitopiaS6/LitopiaS6"
  [litopia-s7]="LitopiaS7-BuildInit/LitopiaS7"
  [litopia-s8]="LitopiaS8/LitopiaS8"
  [litopia-crea-2019-2021]="LitopiaCréa2019-2021/world"
  [litopia-crea-2021-2023]="LitopiaCréa2021-2023/LitopiaCréaS6"
  [litopia-crea-2023-2026]="LitopiaCrea2023-2026/LtiopiaCrea"
)
ORDER=(litopia-s7 litopia-crea-2019-2021 litopia-crea-2021-2023 litopia-crea-2023-2026 litopia-bettermc litopia-corona litopia-s3 litopia-s8 litopia-s4 litopia-s6)  # du plus petit au plus gros

if (( $# == 0 )); then
  echo "Usage : $0 <saison>... | all" >&2
  echo "Saisons : ${ORDER[*]}" >&2
  exit 1
fi
selection=("$@")
[[ "$1" == all ]] && selection=("${ORDER[@]}")

for world in "${selection[@]}"; do
  [[ -n "${WORLDS[$world]:-}" ]] || { echo "ERREUR : saison inconnue « $world » (connues : ${ORDER[*]})" >&2; exit 1; }
  [[ -f "$ARCHIVE/${WORLDS[$world]}/level.dat" ]] || { echo "ERREUR : pas de level.dat dans $ARCHIVE/${WORLDS[$world]}" >&2; exit 1; }
done

for world in "${selection[@]}"; do
  src="$ARCHIVE/${WORLDS[$world]}"
  echo "=== $world : $src -> $DEST/$world/"
  # session.lock : verrou d'un serveur en marche, sans intérêt pour l'archive
  rsync -rlt --partial --info=progress2 --human-readable --exclude session.lock \
    "$src/" "$DEST/$world/"
done
echo "=== Terminé. Rendu : make maps-render MAPS=$(IFS=,; echo "${selection[*]}")"
