#!/usr/bin/env bash
# Actualiza InventaWISP en la VM: trae el código y reconstruye la app.
set -euo pipefail
cd "$(dirname "$0")/.."
git pull --ff-only
sudo docker compose up -d --build
sudo docker compose ps
