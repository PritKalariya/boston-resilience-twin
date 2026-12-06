# The agent service image (#173, ADR-037). Build from the repository root, which is the context:
#   docker build -f Agents/Dockerfile --target test -t agents:test .        # CI
#   docker build -f Agents/Dockerfile --target runtime -t agents .
# Stages: `app` (the code, the brief's settings and the packages), `test` (adds the tests and the contract
# fixtures, on the exact packages that ship), `runtime` (what Cloud Run runs).
# The base is the one Model-Development/Dockerfile pins: the multi-arch index of python:3.12.13-slim, by
# digest, so a rebuilt tag cannot change the image under Model-Development/requirements.lock.
FROM python:3.12.13-slim@sha256:229a2c5bfa27522db7815ea81f9bed70af17ccb9de9fc7ad142b1877b5830d36 AS app

ENV PIP_ROOT_USER_ACTION=ignore \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src
WORKDIR /app

# -c keeps every package the training image's lock pins at the lock's version, as Serving/Dockerfile does.
# pip check fails the build if the installed set is inconsistent.
COPY Model-Development/requirements.lock /app/Model-Development/requirements.lock
COPY Agents/requirements.txt /app/Agents/requirements.txt
RUN pip install --no-cache-dir -r Agents/requirements.txt -c Model-Development/requirements.lock \
    && pip check

# The contract schemas (#159), the brief's rules and labels, and the code.
COPY docs/contracts/schemas /app/contracts/schemas
COPY Agents/config /app/config
COPY Agents/src /app/src

# A non-root user that owns nothing under /app: the packages, the code and the settings are root-owned and
# read-only to it.
RUN useradd --create-home --uid 10001 app
USER app


FROM app AS test

USER root
COPY Agents/requirements-test.txt /app/Agents/requirements-test.txt
RUN pip install --no-cache-dir -r Agents/requirements-test.txt -c Model-Development/requirements.lock \
    && pip check
# The D5 fixtures the tests build a brief from (docs/contracts/fixtures), at the contract's own paths.
COPY docs/contracts/fixtures/forecasts/2026-11-26.parquet docs/contracts/fixtures/forecasts/2026-11-26.brief.json \
     /app/contracts/fixtures/forecasts/
COPY docs/contracts/fixtures/forecast-rows/2026-11-25/features.parquet /app/contracts/fixtures/forecast-rows/2026-11-25/
COPY docs/contracts/fixtures/manifests/2026-11-25.json /app/contracts/fixtures/manifests/
COPY docs/contracts/fixtures/monitoring/2026-11-27.json docs/contracts/fixtures/monitoring/2026-12-03.json \
     /app/contracts/fixtures/monitoring/
# The deploy script and its settings (#173 part 2), which test_deploy.py runs with fakes.
COPY Agents/scripts /app/scripts
COPY Agents/deploy.csv /app/Agents/deploy.csv
COPY Agents/tests /app/tests
# Only here does the user own /app, so pytest and coverage can write their files there.
RUN chown app:app /app
USER app


FROM app AS runtime

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('PORT', '8080'), timeout=4)"]

CMD ["python", "-m", "agents"]
