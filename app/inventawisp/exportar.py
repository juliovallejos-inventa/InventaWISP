"""Exportar listas como MikroWISP (botón guardar de la barra de tabla): Imprimir, CSV, Excel y PDF.

El navegador manda {titulo, columnas, filas, formato}; aquí se arma el archivo. Las tablas paginadas en el servidor
(Facturas) mandan todas las filas filtradas, no solo la página visible.
"""
import csv
import html as _html
import io
import re

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

r = APIRouter()


def _nombre(t: str) -> str:
    return re.sub(r"[^\w\- ]", "", t or "Lista").strip() or "Lista"


def csv_bytes(columnas, filas) -> bytes:
    b = io.StringIO()
    w = csv.writer(b, quoting=csv.QUOTE_ALL)
    w.writerow(list(columnas) + [""])
    for f in filas:
        w.writerow(list(f) + [""])
    return b.getvalue().encode("utf-8")


def xlsx_bytes(titulo, columnas, filas) -> bytes:
    import openpyxl
    from openpyxl.styles import Font
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = (titulo or "Lista")[:30]
    ws.append([titulo])
    ws.append(list(columnas))
    for c in ws[1] + ws[2]:
        c.font = Font(bold=True)
    for f in filas:
        ws.append(list(f))
    for i, col in enumerate(columnas, 1):
        largo = max([len(str(col))] + [len(str(f[i - 1])) for f in filas[:500] if i - 1 < len(f)])
        ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = min(max(10, largo * 1.2), 54)
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def pdf_bytes(titulo, columnas, filas) -> bytes:
    from fpdf import FPDF
    pdf = FPDF(orientation="L", unit="mm", format="A4")
    pdf.set_auto_page_break(True, 10)
    pdf.set_margins(8, 8, 8)
    lat = lambda t: str(t if t is not None else "").encode("latin-1", "replace").decode("latin-1")  # noqa: E731
    ancho_util = 297 - 16
    pdf.set_font("Helvetica", size=6)
    pesos = [max(pdf.get_string_width(lat(c)) + 2, *[min(pdf.get_string_width(lat(f[i])) + 2, 60) for f in filas[:300] if i < len(f)] or [8])
             for i, c in enumerate(columnas)]
    k = ancho_util / max(sum(pesos), 1)
    anchos = [p * k for p in pesos]

    def cabecera():
        pdf.set_font("Helvetica", "B", 7)
        pdf.set_fill_color(242, 242, 242)
        for a, c in zip(anchos, columnas):
            pdf.cell(a, 6, lat(c)[:60], border=1, align="C", fill=True)
        pdf.ln()
        pdf.set_font("Helvetica", size=6)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 11)
    pdf.cell(0, 8, lat(titulo), align="C")
    pdf.ln(9)
    cabecera()
    for n, f in enumerate(filas):
        if pdf.get_y() > 200:
            pdf.add_page()
            cabecera()
        pdf.set_fill_color(249, 249, 249) if n % 2 else pdf.set_fill_color(255, 255, 255)
        for a, v in zip(anchos, f):
            t = lat(v)
            while t and pdf.get_string_width(t) > a - 1:
                t = t[:-1]
            pdf.cell(a, 5, t, border="B", fill=True)
        pdf.ln()
    return bytes(pdf.output())


def imprimir_html(titulo, columnas, filas) -> str:
    e = _html.escape
    cuerpo = "".join("<tr>" + "".join(f"<td>{e(str(v))}</td>" for v in f) + "</tr>" for f in filas)
    return (f"<html><head><meta charset='utf-8'><title>{e(titulo)}</title><style>@page{{size:A4 landscape;margin:8mm}}"
            "body{font-family:Arial;font-size:10px}h1{font-size:16px;text-align:center}table{border-collapse:collapse;width:100%}"
            "th{background:#f2f2f2;border:1px solid #ccc;padding:4px}td{border-bottom:1px solid #eee;padding:3px 4px}</style></head>"
            f"<body onload='window.print()'><h1>{e(titulo)}</h1><table><tr>{''.join(f'<th>{e(c)}</th>' for c in columnas)}</tr>{cuerpo}</table></body></html>")


def responder(formato: str, titulo: str, columnas, filas):
    nom = _nombre(titulo)
    if formato == "csv":
        return Response(csv_bytes(columnas, filas), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{nom}.csv"'})
    if formato == "excel":
        return Response(xlsx_bytes(titulo, columnas, filas),
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="{nom}.xlsx"'})
    if formato == "pdf":
        return Response(pdf_bytes(titulo, columnas, filas), media_type="application/pdf",
                        headers={"Content-Disposition": f'attachment; filename="{nom}.pdf"'})
    return HTMLResponse(imprimir_html(titulo, columnas, filas))


@r.post("/exportar")
async def exportar(request: Request):
    form = await request.form()
    import json
    d = json.loads(form.get("datos") or "{}")
    cols = [str(c) for c in d.get("columnas") or []][:60]
    filas = [[("" if v is None else str(v)) for v in f][:60] for f in (d.get("filas") or [])][:50000]
    return responder(form.get("formato") or "csv", str(d.get("titulo") or "Lista")[:120], cols, filas)
