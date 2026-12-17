"""Shared test setup: no live model calls from the HS proposer.

The chat tests fake the agent runner; without this, /chat would also call
Vertex for HS-family proposals (slow, billed, needs credentials).
"""

import pytest


@pytest.fixture(autouse=True)
def _no_hs_proposer(monkeypatch):
  monkeypatch.setenv("HS_PROPOSER", "0")
