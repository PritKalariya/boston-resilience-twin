# The Monitoring image (#163, ADR-037 decision 4). Build from the repository root, which is the context
# (the image copies the contract schemas from docs/contracts):
#   docker build -f Monitoring/Dockerfile --target runtime -t brt-monitor:local .   # what monitor.yml runs
#   docker build -f Monitoring/Dockerfile --target test -t brt-monitor:test .       # CI (component-ci.yml)
# Two stages, as in .github/component-template: `runtime` ships (requirements.txt, the schemas and src/);
# `test` adds jq, the test packages, the contract fixtures, the two workflow files and tests/ on top of it.
# The base is the one Model-Development/Dockerfile pins: the multi-arch index of python:3.12.13-slim, by
# digest, so a rebuilt tag cannot change the image.

FROM python:3.12.13-slim@sha256:229a2c5bfa27522db7815ea81f9bed70af17ccb9de9fc7ad142b1877b5830d36 AS runtime

ENV PIP_ROOT_USER_ACTION=ignore \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src
WORKDIR /app

# pip runs as root; pip check fails the build if the installed set is inconsistent.
COPY Monitoring/requirements.txt /app/Monitoring/requirements.txt
RUN pip install --no-cache-dir -r Monitoring/requirements.txt \
    && pip check

COPY docs/contracts/schemas /app/contracts/schemas
COPY Monitoring/src /app/src

# A non-root user that owns nothing under /app: the packages, the schemas and the code stay root-owned.
RUN useradd --create-home --uid 10001 app
USER app


FROM runtime AS test

USER root
# jq for test_workflow_steps.py, which runs monitor.yml's step scripts as the runner does (the runner has
# jq). Debian trixie's package, unpinned: the archive drops a superseded build, so a pinned version would
# stop building at its next security update. It was 1.7.1-6+deb13u4 on 2026-12-01. Test stage only.
RUN apt-get update \
    && apt-get install -y --no-install-recommends jq \
    && rm -rf /var/lib/apt/lists/*
COPY Monitoring/requirements-test.txt /app/Monitoring/requirements-test.txt
RUN pip install --no-cache-dir -r Monitoring/requirements-test.txt \
    && pip check
COPY docs/contracts/fixtures/monitoring /app/contracts/fixtures/monitoring
COPY docs/contracts/fixtures/manifests /app/contracts/fixtures/manifests
# The workflow tests check monitor.yml and the dispatch inputs it sends to model.yml.
COPY .github/workflows/monitor.yml .github/workflows/model.yml /app/.github/workflows/
COPY Monitoring/tests /app/tests
# Only here does the user own /app, so pytest and coverage can write their files there.
RUN chown app:app /app
USER app
