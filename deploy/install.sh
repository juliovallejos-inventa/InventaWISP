#!/usr/bin/env bash
# Base del servidor InventaWISP en Debian 13: actualizaciones, Docker, firewall y hora de Lima.
# Uso: sudo bash deploy/install.sh
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo "Ejecuta con sudo"; exit 1; }
export DEBIAN_FRONTEND=noninteractive

apt-get update -y
apt-get upgrade -y
apt-get install -y ca-certificates curl git ufw chrony openssl qemu-guest-agent mariadb-client htop
timedatectl set-timezone America/Lima

if ! command -v docker >/dev/null 2>&1; then
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  . /etc/os-release
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian ${VERSION_CODENAME} stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update -y
  apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
  systemctl enable --now docker
fi
[ -n "${SUDO_USER:-}" ] && usermod -aG docker "${SUDO_USER}"

ufw default deny incoming
ufw default allow outgoing
for port in 22 80 443; do ufw allow "$port"/tcp; done
ufw --force enable

mkdir -p /opt/inventawisp/data /opt/inventawisp/backups
echo "Listo."
