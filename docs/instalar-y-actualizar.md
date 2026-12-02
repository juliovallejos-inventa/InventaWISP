# Instalar y actualizar InventaWISP

## Instalar en un servidor nuevo (otra empresa)
Requisitos: Debian 12 o 13 con internet, 4 vCPU / 8 GB, y la copia de la base de su MikroWISP (`Mikrowisp6`).

```bash
sudo bash instalar-inventawisp.sh inventawisp-X.Y.Z.iwp --volcado Mikrowisp6.sql.gz --dominio wisp.suempresa.com
```

El instalador verifica la firma del paquete, instala Docker y el firewall, copia el sistema a `/opt/inventawisp/sistema`,
crea claves nuevas (`.env`), carga su base, levanta el sistema con HTTPS y activa el respaldo diario (11:55) y el actualizador.
Se entra con los mismos usuarios y claves de MikroWISP.

## Publicar una versión nueva (Inventa)
1. Subir el número en `app/inventawisp/VERSION` (ej. 1.0.2) y desplegar en la VM de Inventa.
2. En la VM: `sudo bash deploy/empaquetar.sh 1.0.2 "Qué cambia"` → `dist/inventawisp-1.0.2.iwp`.
   Firma con la llave privada `/opt/inventawisp/firma/privada.pem` (copia de respaldo en la Mac: `~/.inventawisp/firma_privada.pem`).
   **Sin esa llave no se pueden publicar actualizaciones**: guárdala en un lugar seguro.
3. Enviar el `.iwp` a cada empresa.

## Aplicar una actualización (cada empresa)
Ajustes › **Actualizar sistema** → subir el `.iwp`. El sistema comprueba la firma y que la versión sea más nueva, respalda
la base, guarda la versión actual, instala la nueva y verifica que responda. Si algo falla, vuelve solo a la anterior.
No toca datos, claves (`.env`) ni ajustes. Historial en la misma pantalla.
