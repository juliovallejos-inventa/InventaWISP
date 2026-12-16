# DNS recursivo propio (unbound) para Monitor BlackList: Spamhaus no responde a consultas que llegan por DNS públicos
# (1.1.1.1, 8.8.8.8). Solo escucha en la red interna de docker; no publica puertos.
FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends unbound ca-certificates && rm -rf /var/lib/apt/lists/*
COPY unbound.conf /etc/unbound/unbound.conf
CMD ["unbound", "-d", "-c", "/etc/unbound/unbound.conf"]
