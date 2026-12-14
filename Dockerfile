FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY simulator ./simulator
RUN pip install . && useradd --create-home --uid 1000 csms

USER csms
EXPOSE 9000 8080

CMD ["python", "-m", "ocpp_csms"]
