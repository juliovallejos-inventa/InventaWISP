#!/usr/bin/env bash
# Crea la VM de InventaWISP (facturación) en Proxmox con Debian 13 (imagen cloud) ya configurada.
# Ejecutar en la Shell del nodo Proxmox, como root:   bash proxmox-crear-vm.sh
# No modifica ninguna otra VM.
set -euo pipefail

NAME=inventawisp
IP=10.240.0.29/28
GW=10.240.0.17
DNS="1.1.1.1 8.8.8.8"
BRIDGE=vmbr_sfp03
CORES=4
MEM=8192
DISK=100G
USER_VM=inventa
IMG_URL=https://cloud.debian.org/images/cloud/trixie/latest/debian-13-genericcloud-amd64.qcow2
IMG=/var/lib/vz/template/iso/debian-13-genericcloud-amd64.qcow2
SNIP_DIR=/var/lib/vz/snippets
SNIP=inventawisp-vendor.yaml
# Llave pública de la Mac de Julio (para que Claude entre por SSH sin contraseña)
SSH_PUBKEY='ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAILt2ejvWaI8+CkKdaB/lkrCLU/K7qi0m5iNsqnH4YPkG juliovallejos@MacBook-Pro-M1-Max-de-Julio.local'

echo "== Comprobaciones"
ip link show "$BRIDGE" >/dev/null || { echo "No existe el bridge $BRIDGE"; exit 1; }
if ping -c 2 -W 1 "${IP%/*}" >/dev/null 2>&1; then echo "La IP ${IP%/*} ya responde: está en uso. Abortando."; exit 1; fi
if qm list | awk '{print $2}' | grep -qx "$NAME"; then echo "Ya existe una VM llamada $NAME. Abortando."; exit 1; fi

echo; echo "Almacenamientos disponibles para discos de VM:"
pvesm status --content images
read -rp "Escribe el nombre del almacenamiento a usar (columna Name): " STORAGE
pvesm status --content images | awk 'NR>1{print $1}' | grep -qx "$STORAGE" || { echo "Almacenamiento no válido"; exit 1; }

read -rsp "Contraseña para el usuario '$USER_VM' de la VM: " PASS; echo
read -rsp "Repite la contraseña: " PASS2; echo
[ "$PASS" = "$PASS2" ] && [ -n "$PASS" ] || { echo "Las contraseñas no coinciden"; exit 1; }

VMID=$(pvesh get /cluster/nextid)
echo "== Se creará la VM $VMID ($NAME): $CORES vCPU, $MEM MB, $DISK en $STORAGE, $IP por $BRIDGE"
read -rp "¿Continuar? (s/n): " OK; [ "$OK" = "s" ] || exit 0

echo "== Descargando imagen de Debian 13"
mkdir -p "$(dirname "$IMG")"
[ -f "$IMG" ] || wget -q --show-progress -O "$IMG" "$IMG_URL"

echo "== Configuración inicial de la VM (cloud-init)"
mkdir -p "$SNIP_DIR"
cat > "$SNIP_DIR/$SNIP" <<CLOUD
#cloud-config
timezone: America/Lima
ssh_pwauth: true
package_update: true
packages: [qemu-guest-agent, git, sudo, curl, ca-certificates]
runcmd:
  - systemctl enable --now qemu-guest-agent
CLOUD
# El almacenamiento 'local' necesita permitir 'snippets' para guardar ese archivo.
CONTENT=$(pvesh get /storage/local --output-format json | python3 -c 'import sys,json;print(json.load(sys.stdin).get("content",""))')
if ! echo "$CONTENT" | grep -q snippets; then
  echo "Habilitando el tipo 'snippets' en el almacenamiento local (no afecta a otras VM)"
  pvesm set local --content "${CONTENT:+$CONTENT,}snippets"
fi

KEYFILE=$(mktemp); echo "$SSH_PUBKEY" > "$KEYFILE"

echo "== Creando la VM"
qm create "$VMID" --name "$NAME" --memory "$MEM" --cores "$CORES" --cpu host \
  --net0 "virtio,bridge=$BRIDGE" --scsihw virtio-scsi-single --agent enabled=1 \
  --ostype l26 --onboot 1
qm set "$VMID" --scsi0 "$STORAGE:0,import-from=$IMG,discard=on,ssd=1"
qm set "$VMID" --ide2 "$STORAGE:cloudinit" --boot order=scsi0 --serial0 socket --vga serial0
qm resize "$VMID" scsi0 "$DISK"
qm set "$VMID" --ciuser "$USER_VM" --cipassword "$PASS" --sshkeys "$KEYFILE" \
  --ipconfig0 "ip=$IP,gw=$GW" --nameserver "$DNS" \
  --cicustom "vendor=local:snippets/$SNIP"
rm -f "$KEYFILE"
qm start "$VMID"

echo
echo "Listo. VM $VMID arrancando. En 1-2 minutos entra por SSH:  ssh $USER_VM@${IP%/*}"
