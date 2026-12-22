import os

import pytest


@pytest.fixture(autouse=True)
def no_locator_settings(monkeypatch):
    """The developer's own LOCATOR_* variables must not change what a test does."""
    for name in [n for n in os.environ if n.startswith("LOCATOR_")]:
        monkeypatch.delenv(name)
