FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PORT=8080

WORKDIR /app

# System packages: ffmpeg for thumbnails and previews. aria2 is optional and not used by the code.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Install Python packages first so this layer is cached.
# Build tools are added only if a wheel is missing (for example TgCrypto
# on an unusual CPU) and are removed in the same layer.
COPY requirements.txt .
RUN pip install --only-binary=TgCrypto -r requirements.txt \
    || ( apt-get update \
         && apt-get install -y --no-install-recommends gcc libc6-dev \
         && pip install -r requirements.txt \
         && apt-get purge -y --auto-remove gcc libc6-dev \
         && rm -rf /var/lib/apt/lists/* )

# Copy the code.
COPY . .

EXPOSE 8080

CMD ["python3", "bot.py"]
