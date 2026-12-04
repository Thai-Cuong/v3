# Shopee Video Studio V3 — Signer Pool (Qiling ARM64 3-Layer 76B)
# Mandatory glibc base image (python:3.12-slim-bookworm) for unicorn/qiling/tls-client.
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SVS_SIGNER_HOST=0.0.0.0 \
    SVS_SIGNER_PORT=9091 \
    SVS_SIGNER_WORKERS=2 \
    SVS_PROVISION_WORKERS=1 \
    SVS_MAX_SIGNS_PER_WORKER=100 \
    SVS_MAX_PROVISIONS_PER_WORKER=4 \
    SVS_SIGNER_TIMEOUT_SEC=25.0 \
    SVS_PROVISION_TIMEOUT_SEC=90.0 \
    SVS_ROOTFS_PATH=/opt/svs/native/arm64_rootfs \
    SVS_SIGNER_SRC_DIR=/opt/svs/native/signer_src \
    SVS_PROFILES_DIR=/opt/svs/native/profiles \
    SVS_S22_ASSETS_DIR=/opt/svs/native/s22_assets

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
        libstdc++6 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY pool_server.py /app/pool_server.py
COPY device_gen_3layer.py /app/device_gen_3layer.py
COPY qiling_runtime /app/qiling_runtime

RUN groupadd -r svs && useradd -r -g svs -d /app -s /sbin/nologin svs \
    && mkdir -p /opt/svs/native/profiles \
    && chown -R svs:svs /app /opt/svs/native/profiles

USER svs

EXPOSE 9091

CMD ["python", "-u", "pool_server.py"]
