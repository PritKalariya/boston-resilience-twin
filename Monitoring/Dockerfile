# The Monitoring image (#163, #169, ADR-037 decision 4). Build from the repository root, which is the context
# (the image copies the contract schemas and three config files from outside Monitoring/):
#   docker build -f Monitoring/Dockerfile --target runtime -t brt-monitor:local .   # what monitor.yml runs
#   docker build -f Monitoring/Dockerfile --target test -t brt-monitor:test .       # CI (component-ci.yml)
# Two stages, as in .github/component-template: `runtime` ships (requirements.txt, the schemas, the metric
# descriptors, the config files and src/); `test` adds jq, the test packages, the contract fixtures, the two
# workflow files and tests/ on top of it.
# The base is the one Model-Development/Dockerfile pins: the multi-arch index of python:3.12.13-slim, by
# digest, so a rebuilt tag cannot change the image.

FROM python:3.12.13-slim@sha256:229a2c5bfa27522db7815ea81f9bed70af17ccb9de9fc7ad142b1877b5830d36 AS runtime

# LightGBM loads the OpenMP runtime, a system library pip cannot install (the served model, #169). The one apt
# step of the runtime stage, as root, as in Serving/Dockerfile.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# DO_NOT_TRACK turns off Evidently's usage telemetry; the image also runs with --network none.
ENV PIP_ROOT_USER_ACTION=ignore \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    DO_NOT_TRACK=1
WORKDIR /app

# -c keeps every package the training image's lock pins at the lock's version, so the saved model is scored
# with the libraries it was trained with (as in Serving/Dockerfile). pip runs as root; pip check fails the
# build if the installed set is inconsistent.
COPY Model-Development/requirements.lock /app/Model-Development/requirements.lock
COPY Monitoring/requirements.txt /app/Monitoring/requirements.txt
RUN pip install --no-cache-dir -r Monitoring/requirements.txt -c Model-Development/requirements.lock \
    && pip check

COPY docs/contracts/schemas /app/contracts/schemas
COPY docs/contracts/fixtures/metrics/metric-names.json /app/contracts/metric-names.json
# The model inputs (use_in_model) and the poverty groups, as committed: the drift report's columns and the
# fairness groups come from the same files training uses.
COPY Data-Pipeline/config/feature_catalog.csv /app/config/feature_catalog.csv
COPY Model-Development/config/poverty_groups.csv /app/config/poverty_groups.csv
COPY Monitoring/src /app/src
# The decide step (#170): the retraining rule and its frozen thresholds, from Retraining-Controller/.
COPY Retraining-Controller/src/retraining /app/src/retraining
COPY Retraining-Controller/config/thresholds.yaml /app/config/thresholds.yaml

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
RUN pip install --no-cache-dir -r Monitoring/requirements-test.txt -c Model-Development/requirements.lock \
    && pip check
COPY docs/contracts/fixtures/monitoring /app/contracts/fixtures/monitoring
COPY docs/contracts/fixtures/manifests /app/contracts/fixtures/manifests
COPY docs/contracts/fixtures/forecasts /app/contracts/fixtures/forecasts
COPY docs/contracts/fixtures/forecast-rows /app/contracts/fixtures/forecast-rows
# The workflow tests check monitor.yml, the dispatch inputs it sends to model.yml, and that it sets up Python as
# deploy.yml does.
COPY .github/workflows/monitor.yml .github/workflows/model.yml .github/workflows/deploy.yml /app/.github/workflows/
# The alerting tests (#171) read the dashboard and alert policies' Terraform and the runbook sections they link.
COPY Deployment/terraform/monitoring.tf Deployment/terraform/variables.tf Deployment/terraform/secrets.tf Deployment/terraform/dashboard.json.tftpl /app/terraform/
COPY docs/runbook/monitoring.md /app/runbook/monitoring.md
COPY Monitoring/tests /app/tests
# Only here does the user own /app, so pytest and coverage can write their files there.
RUN chown app:app /app
USER app
