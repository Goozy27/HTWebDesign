# Container image for a mix node (also used for the client and admin commands).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Install dependencies first for better layer caching.
COPY requirements.txt ./
RUN pip install -r requirements.txt

# Install the package itself.
COPY pyproject.toml README.md ./
COPY mixnet ./mixnet
RUN pip install .

# Config (keys, directory) is mounted here at runtime.
VOLUME ["/config"]

# `docker run <img> node --config /config/node.json`, etc.
ENTRYPOINT ["python", "-m", "mixnet"]
CMD ["--help"]
