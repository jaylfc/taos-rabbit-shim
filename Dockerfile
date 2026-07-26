FROM python:3.11-slim

LABEL org.opencontainers.image.title="taos-rabbit-shim"
LABEL org.opencontainers.image.description="OpenClaw WebSocket gateway → taOS A2A bus bridge for Rabbit R1"
LABEL org.opencontainers.image.version="0.1.0"

RUN pip install --no-cache-dir aiohttp pyqrcode pypng

RUN groupadd -r taos && useradd -r -g taos -m taos

WORKDIR /app
COPY shim.py .

RUN mkdir -p /home/taos/.taos-rabbit-shim && chown -R taos:taos /app /home/taos/.taos-rabbit-shim

EXPOSE 18789
USER taos

ENV TAOSMD_URL=http://172.17.0.1:7900
ENV TAOS_R1_PORT=18789

HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:18789/')" || exit 1

ENTRYPOINT ["python3", "shim.py"]
