FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    # Runs with a read-only root filesystem: everything written goes to /tmp.
    HOME=/tmp \
    TMPDIR=/tmp

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install . && rm -rf /app

RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin smutje
USER 10001

ENTRYPOINT ["smutje"]
