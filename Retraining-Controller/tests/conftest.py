"""Shared test setup (#170): no network, the contract fixtures and a thresholds file.

Tests use fixture files and fakes only, never the network. CI also runs the container with `--network none`;
the guard below is the same as .github/component-template/tests/conftest.py: Unix sockets and loopback stay
allowed. The tests run in the image (WORKDIR /app, tests at /app/tests) and in a checkout (Monitoring/tests),
so every path is found from either layout. The guard is Monitoring/tests/conftest.py's.
"""

from __future__ import annotations

import shutil
import textwrap
import socket
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent


def first_existing(*candidates: Path) -> Path:
    for candidate in candidates:
        if candidate.exists():
            return candidate
    raise FileNotFoundError(f"none of {[str(c) for c in candidates]}")


FIXTURES = first_existing(HERE.parent / "contracts" / "fixtures", HERE.parents[1] / "docs" / "contracts" / "fixtures")
WORKFLOWS = first_existing(HERE.parent / ".github" / "workflows", HERE.parents[1] / ".github" / "workflows")


class NetworkBlocked(RuntimeError):
    pass


LOOPBACK = {"127.0.0.1", "::1"}


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    real_connect = socket.socket.connect
    real_lookup = socket.getaddrinfo

    def guarded_connect(sock, address):
        if sock.family == getattr(socket, "AF_UNIX", None):
            return real_connect(sock, address)
        if isinstance(address, tuple) and address[0] in LOOPBACK:
            return real_connect(sock, address)
        raise NetworkBlocked(f"test tried to connect to {address!r}; use a fixture file or a fake instead")

    def blocked_lookup(host, *args, **kwargs):
        if host in LOOPBACK:
            return real_lookup(host, *args, **kwargs)
        raise NetworkBlocked(f"test tried to look up {host!r}; use a fixture file or a fake instead")

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket, "getaddrinfo", blocked_lookup)


THRESHOLDS = """\
f1_decay:
  margin: 0.10
  min_positives: 20
drift:
  share: 0.20
  days: 3
fairness:
  gap: 0.15
  min_group_positives: 5
cooldown_days: 14
alerts:
  drift_share: 0.35
"""


@pytest.fixture
def thresholds_file(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "thresholds.yaml"
    path.write_text(textwrap.dedent(THRESHOLDS), encoding="utf-8")
    monkeypatch.setenv("RETRAINING_THRESHOLDS", str(path))
    return path


@pytest.fixture
def bucket(tmp_path) -> Path:
    root = tmp_path / "bucket"
    (root / "monitoring" / "decisions").mkdir(parents=True)
    return root


def put_fixture(bucket: Path, fixture: str, target: str) -> Path:
    destination = bucket / target
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(FIXTURES / fixture, destination)
    return destination
