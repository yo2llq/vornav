"""Shared test fixtures."""

from __future__ import annotations

import shutil
import tempfile

import pytest

from vornav.common.config import Config


@pytest.fixture
def run_dir():
    # ipc:// socket paths are limited to ~100 characters, so avoid pytest's long tmp paths
    d = tempfile.mkdtemp(prefix="vn", dir="/tmp")
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def cfg(run_dir):
    c = Config()
    c.general.run_dir = run_dir
    c.general.state_dir = run_dir
    c.general.heartbeat_s = 0.1
    c.sdr.sample_rate = 1_200_000.0
    c.nav.db_path = f"{run_dir}/navdb.sqlite"
    return c
