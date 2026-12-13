FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PYTHONPATH=/app
ENV PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
    ffmpeg \
    libmediainfo0v5 \
    ca-certificates \
    gcc \
    build-essential && \
    rm -rf /var/lib/apt/lists/*

COPY requirements.txt /app/requirements.txt

RUN pip install --no-cache-dir \
    -r /app/requirements.txt && \
    python -m playwright install --with-deps chromium && \
    rm -rf /var/lib/apt/lists/*

COPY . /app/

RUN test -f /app/bot.py || \
    (echo "ERROR: bot.py is missing" && exit 1)

RUN python -m compileall -q \
    /app/bot.py \
    /app/core \
    /app/handlers \
    /app/plugins

EXPOSE 8080

CMD ["python", "-u", "/app/bot.py"]
