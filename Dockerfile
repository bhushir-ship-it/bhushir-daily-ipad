FROM python:3.12-slim-trixie

# Libraries Calibre's ebook-convert needs to run headless, plus a serif font for the cover.
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates curl xz-utils tzdata fonts-dejavu-core \
        libegl1 libopengl0 libgl1 libglx0 libxcb-cursor0 libxkbcommon0 libxkbfile1 \
        libnss3 libfontconfig1 libxcomposite1 libxdamage1 libxrandr2 libxtst6 \
        libdbus-1-3 libasound2t64 \
    && rm -rf /var/lib/apt/lists/*

# Official Calibre build (newer recipes than Debian's package). Rebuild the image
# to pick up a newer Calibre when the Bloomberg recipe breaks.
RUN curl -fsSL -o /tmp/calibre-installer.sh https://download.calibre-ebook.com/linux-installer.sh \
    && sh /tmp/calibre-installer.sh install_dir=/opt isolated=y \
    && rm /tmp/calibre-installer.sh \
    && ln -s /opt/calibre/ebook-convert /usr/local/bin/ebook-convert \
    && ebook-convert --version

WORKDIR /app
COPY pyproject.toml README.md ./
COPY bhushir_daily ./bhushir_daily
RUN pip install --no-cache-dir .

# config.yaml and .env are mounted into /data, with output/, state/ next to them.
WORKDIR /data
ENV PYTHONUNBUFFERED=1 \
    QTWEBENGINE_CHROMIUM_FLAGS="--no-sandbox" \
    CALIBRE_CONFIG_DIRECTORY=/data/.calibre

ENTRYPOINT ["python", "-m", "bhushir_daily", "--config", "/data/config.yaml"]
CMD ["--schedule", "06:30"]
