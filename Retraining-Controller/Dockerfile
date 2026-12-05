# The Retraining-Controller image (#170): the rule, the decide step and the replay. Build from the repository
# root, which is the context: the replay reuses Monitoring's grading and drift code (D15), so the image holds
# Monitoring/src and its packages as well as this component's.
#   docker build -f Retraining-Controller/Dockerfile --target runtime -t brt-retrain:local .   # the replay
#   docker build -f Retraining-Controller/Dockerfile --target test -t brt-retrain:test .       # CI
# The monitor workflow runs the decide step in the Monitoring image, which copies src/retraining and the
# thresholds file too (Monitoring/Dockerfile). The base, the apt step and the Monitoring install match
# Monitoring/Dockerfile line for line, so on one runner the second build reuses those layers.

FROM python:3.12.13-slim@sha256:229a2c5bfa27522db7815ea81f9bed70af17ccb9de9fc7ad142b1877b5830d36 AS runtime

RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

ENV PIP_ROOT_USER_ACTION=ignore \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    DO_NOT_TRACK=1
WORKDIR /app

COPY Model-Development/requirements.lock /app/Model-Development/requirements.lock
COPY Monitoring/requirements.txt /app/Monitoring/requirements.txt
RUN pip install --no-cache-dir -r Monitoring/requirements.txt -c Model-Development/requirements.lock \
    && pip check
COPY Retraining-Controller/requirements.txt /app/Retraining-Controller/requirements.txt
RUN pip install --no-cache-dir -r Retraining-Controller/requirements.txt -c Model-Development/requirements.lock \
    && pip check

COPY docs/contracts/schemas /app/contracts/schemas
COPY docs/contracts/fixtures/metrics/metric-names.json /app/contracts/metric-names.json
COPY Data-Pipeline/config/feature_catalog.csv /app/config/feature_catalog.csv
COPY Model-Development/config/poverty_groups.csv /app/config/poverty_groups.csv
COPY Retraining-Controller/config/thresholds.yaml /app/config/thresholds.yaml
COPY Monitoring/src /app/src
COPY Retraining-Controller/src /app/src

RUN useradd --create-home --uid 10001 app
USER app


FROM runtime AS test

USER root
COPY Retraining-Controller/requirements-test.txt /app/Retraining-Controller/requirements-test.txt
RUN pip install --no-cache-dir -r Retraining-Controller/requirements-test.txt -c Model-Development/requirements.lock \
    && pip check
COPY docs/contracts/fixtures/monitoring /app/contracts/fixtures/monitoring
COPY docs/contracts/fixtures/manifests /app/contracts/fixtures/manifests
COPY .github/workflows/monitor.yml /app/.github/workflows/monitor.yml
COPY Retraining-Controller/tests /app/tests
RUN chown app:app /app
USER app
