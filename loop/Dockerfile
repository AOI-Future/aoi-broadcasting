# CH3 loop streamer. Separate image from CH1/CH2 (root Dockerfile).
FROM python:3.11-slim

RUN apt-get update && \
    apt-get install -y --no-install-recommends ffmpeg && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY stream.py healthcheck.py ./

RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin streamer && \
    mkdir -p /data/loop

USER streamer
CMD ["python", "-u", "stream.py"]
