import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from paper_desk.config import DEFAULT


@pytest.fixture
def cfg():
    return DEFAULT
