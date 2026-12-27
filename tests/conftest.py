import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))

from tests.work import Work


@pytest.fixture
def work(tmp_path: Path) -> Work:
    return Work(tmp_path)
