"""Documentos como PDF de verdad (igual que MikroWISP): el HTML de la plantilla se imprime con Chromium sin interfaz
y el navegador lo abre en su visor de PDF, listo para imprimir o descargar.

Con ?html=1 se devuelve el HTML de siempre (útil para revisar plantillas)."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile

from fastapi import Request
from fastapi.responses import Response

BASE = "http://127.0.0.1:8000/"  # la app dentro del contenedor (logo, imágenes con ruta relativa)
_BARRA = re.compile(r'<div class="noprint"[^>]*>.*?</div>', re.S)


def chromium() -> str | None:
    return shutil.which("chromium") or shutil.which("chromium-browser") or shutil.which("google-chrome")


def html_a_pdf(html: str, titulo: str = "") -> bytes:
    exe = chromium()
    if not exe:
        raise RuntimeError("Chromium no está instalado en el contenedor")
    html = _BARRA.sub("", html).replace("<script>window.print()</script>", "")
    if titulo:  # el visor de PDF muestra este título (como «Comprobante Nº 00065011» en MikroWISP)
        html = re.sub(r"<title>.*?</title>", "", html, flags=re.S | re.I)
    base = (f'<base href="{BASE}">' + (f"<title>{titulo}</title>" if titulo else "")
            + "<style>html,body{margin:0!important;height:auto!important;min-height:0!important}</style>")
    m = re.search(r"<head[^>]*>", html, re.I)
    html = html[:m.end()] + base + html[m.end():] if m else base + html
    if "charset" not in html[:500].lower():
        html = '<meta charset="utf-8">' + html
    with tempfile.TemporaryDirectory() as d:
        src, out = os.path.join(d, "doc.html"), os.path.join(d, "doc.pdf")
        with open(src, "w", encoding="utf-8") as fh:
            fh.write(html)
        subprocess.run([exe, "--headless=new", "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage", "--no-pdf-header-footer",
                        "--run-all-compositor-stages-before-draw", "--virtual-time-budget=5000", "--allow-file-access-from-files",
                        f"--user-data-dir={d}/perfil", f"--print-to-pdf={out}", f"file://{src}"],
                       capture_output=True, timeout=90, check=False)
        if not os.path.exists(out):
            raise RuntimeError("No se pudo generar el PDF")
        with open(out, "rb") as fh:
            return fh.read()


def como_pdf(request: Request | None, resp, nombre: str):
    """Convierte la respuesta HTML de un documento en PDF (inline). Si algo falla, devuelve el HTML imprimible."""
    if request is not None and request.query_params.get("html") == "1":
        return resp
    if getattr(resp, "media_type", "") != "text/html" or getattr(resp, "status_code", 200) != 200:
        return resp
    try:
        pdf = html_a_pdf(resp.body.decode("utf-8", "replace"), nombre)
    except Exception:  # noqa: BLE001
        return resp
    nombre = re.sub(r'[\\/:*?"<>|]', "", nombre).strip() or "documento"
    from urllib.parse import quote
    ascii_ = nombre.encode("ascii", "ignore").decode() or "documento"
    modo = "attachment" if request is not None and request.query_params.get("descargar") == "1" else "inline"
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f"{modo}; filename=\"{ascii_}.pdf\"; filename*=UTF-8''{quote(nombre)}.pdf"})
