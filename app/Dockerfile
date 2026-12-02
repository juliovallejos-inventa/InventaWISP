FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TZ=America/Lima
WORKDIR /app
# ping para «Escanear Red» (Redes IPv4)
# chromium para generar los PDF (facturas, recibos, contratos) como MikroWISP
RUN apt-get update && apt-get install -y --no-install-recommends iputils-ping chromium fonts-liberation fonts-dejavu-core fonts-noto-color-emoji && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY inventawisp ./inventawisp
EXPOSE 8000
CMD ["uvicorn", "inventawisp.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
