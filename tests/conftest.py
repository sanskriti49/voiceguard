from pathlib import Path

import pytest

from voiceguard.policy import read_policy


@pytest.fixture(scope="session")
def default_policy():
    return read_policy(Path("policies/default.yaml"))
