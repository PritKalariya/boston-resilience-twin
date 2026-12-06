"""Shared test setup (#163): no network, and the paths to the contract fixtures and workflow files.

Tests use fixture files and fakes only, never the network. CI also runs the container with `--network none`;
the guard below is the same as .github/component-template/tests/conftest.py: Unix sockets and loopback stay
allowed. The tests run in the image (WORKDIR /app, tests at /app/tests) and in a checkout (Monitoring/tests),
so every path is found from either layout.
"""

from __future__ import annotations

import shutil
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
# The alerting Terraform and its runbook (#171), read by test_alerting.py.
TERRAFORM = first_existing(HERE.parent / "terraform", HERE.parents[1] / "Deployment" / "terraform")
RUNBOOK = first_existing(HERE.parent / "runbook", HERE.parents[1] / "docs" / "runbook")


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


@pytest.fixture
def bucket(tmp_path) -> Path:
    """An empty local copy of the bucket layout: no manifest, no monitoring output, no decision."""
    root = tmp_path / "bucket"
    (root / "manifests").mkdir(parents=True)
    (root / "monitoring" / "decisions").mkdir(parents=True)
    return root


def put_fixture(bucket: Path, fixture: str, target: str) -> Path:
    """Copy one D5 fixture (a path under docs/contracts/fixtures) into the bucket at `target`."""
    destination = bucket / target
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(FIXTURES / fixture, destination)
    return destination
