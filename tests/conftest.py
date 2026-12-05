import importlib.util
import shutil
from pathlib import Path

import pytest

from redline.importer import load_changes
from redline.model import Scope
from redline.store import ReviewStore

FIXTURES = Path(__file__).parent / "fixtures"

# Browser tests need the optional e2e group (`uv run --group e2e ...`); without it they are left out.
collect_ignore_glob = [] if importlib.util.find_spec("playwright") else ["e2e/test_*.py"]
MINI_SCOPE = Scope(r"\section{Framework}\label{sec:fw}", r"\section{Next}\label{sec:next}")


@pytest.fixture(autouse=True)
def redline_home(tmp_path, monkeypatch):
    home = tmp_path / "redline-home"
    monkeypatch.setenv("REDLINE_HOME", str(home))
    return home


@pytest.fixture
def mini_project(tmp_path):
    """A copy of the mini paper in a directory whose name contains a space."""
    project = tmp_path / "paper dir"
    project.mkdir()
    for name in ("mini.tex", "mini_macros.tex"):
        shutil.copy(FIXTURES / "mini" / name, project / name)
    return project / "mini.tex"


@pytest.fixture
def mini_changes():
    return load_changes(FIXTURES / "mini" / "mini_changes.json")


@pytest.fixture
def mini_store(mini_project, mini_changes):
    return ReviewStore.create(mini_project, "r1", "Mini review", mini_changes, MINI_SCOPE)


def short(token: str) -> str:
    """A comment token without the time it carries: comment:<thread>:<message>."""
    import re

    m = re.match(r"^(comment:.+?:m\d+):", token)
    return m.group(1) if m else token
