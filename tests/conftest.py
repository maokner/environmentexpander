"""Tests must never load the operator's persisted gateway credentials."""

import os

import pytest


@pytest.fixture(autouse=True)
def isolate_local_dotenv(monkeypatch, tmp_path):
    from expander import config

    monkeypatch.setattr(config, "PROJECT_ENV", tmp_path / "no-operator-credentials.env")
    for name in list(os.environ):
        if name.startswith("EXPANDER_GATEWAY_"):
            monkeypatch.delenv(name)
