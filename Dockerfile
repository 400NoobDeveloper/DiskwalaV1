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
    -r /app/requirements.txt

COPY . /app/

RUN test -f /app/config.py || \
    (echo "ERROR: config.py is missing" && exit 1)

RUN test -f /app/bot.py || \
    (echo "ERROR: bot.py is missing" && exit 1)

RUN python -m py_compile \
    /app/config.py \
    /app/bot.py

RUN mkdir -p /app/downloads

EXPOSE 10000

CMD ["python", "-u", "/app/bot.py"]
