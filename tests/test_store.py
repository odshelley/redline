import json
import os
from pathlib import Path

import pytest

from redline import store
from redline.model import Scope
from redline.store import ProjectConfig, ReviewStore, atomic_write

FIXTURES_MINI = Path(__file__).parent / "fixtures" / "mini"


def test_create_lays_out_the_folder(mini_project, mini_store):
    folder = mini_project.parent / ".redline" / "r1"
    assert mini_store.folder == folder
    for name in ("review.json", "changes.json", "base.tex", "events.jsonl"):
        assert (folder / name).exists(), name
    assert (mini_project.parent / ".redline" / ".gitignore").read_text() == "*\n"
    assert mini_store.project_dir == mini_project.parent
    assert mini_store.build_dir == folder / "build"


def test_base_is_a_byte_copy_of_the_source(mini_project, mini_store):
    assert (mini_store.folder / "base.tex").read_bytes() == mini_project.read_bytes()
    assert mini_store.base_text() == mini_store.source_text()


def test_reload_round_trip(mini_store):
    mini_store.changes[0].status = "approved"
    mini_store.changes[3].conflict = "edit 1: found 0, expected 1"
    mini_store.save()
    again = ReviewStore(mini_store.folder)
    assert again.review.title == "Mini review"
    assert again.review.scope == Scope(r"\section{Framework}\label{sec:fw}", r"\section{Next}\label{sec:next}")
    assert [c.to_dict() for c in again.changes] == [c.to_dict() for c in mini_store.changes]
    assert again.changes[3].edits[0].regex is True
    assert again.change("A1").status == "approved"
    with pytest.raises(KeyError):
        again.change("nope")


def test_create_refuses_an_existing_folder(mini_project, mini_store, mini_changes):
    with pytest.raises(FileExistsError):
        ReviewStore.create(mini_project, "r1", "again", mini_changes, None)


def test_log_appends_and_survives_reload(mini_store):
    mini_store.log({"type": "decision", "change": "A1"})
    mini_store.log({"type": "decision", "change": "A2"})
    lines = (ReviewStore(mini_store.folder).folder / "events.jsonl").read_text().splitlines()
    events = [json.loads(line) for line in lines]
    assert [e["change"] for e in events] == ["A1", "A2"]
    assert all("time" in e for e in events)


def test_atomic_write_replaces_and_leaves_no_temp(tmp_path):
    target = tmp_path / "f.txt"
    atomic_write(target, "one")
    atomic_write(target, "two")
    assert target.read_text() == "two"
    assert os.listdir(tmp_path) == ["f.txt"]


def test_text_io_keeps_line_endings(tmp_path):
    p = tmp_path / "crlf.tex"
    p.write_bytes(b"a\r\nb\r\nc")
    text = store.read_text(p)
    assert text == "a\r\nb\r\nc"
    store.write_text(p, text)
    assert p.read_bytes() == b"a\r\nb\r\nc"


def test_set_base_replaces_the_snapshot(mini_store):
    mini_store.set_base("new base\n")
    assert ReviewStore(mini_store.folder).base_text() == "new base\n"


def test_config_defaults_and_override(mini_project, mini_store):
    cfg = ProjectConfig.load(mini_project.parent)
    assert cfg.compile == ["latexmk", "-pdf"]
    assert cfg.backup_dir is None
    assert cfg.backup_pattern == "{stem}_before_{review}_{stamp}{suffix}"
    (mini_project.parent / ".redline" / "config.toml").write_text(
        'backup_dir = "notes"\nbackup_pattern = "backup_{stem}_before_{review}_{stamp}{suffix}"\n'
    )
    cfg = ReviewStore(mini_store.folder).config
    assert cfg.backup_dir == "notes"
    assert cfg.backup_pattern.startswith("backup_")


def test_registry_keys_collisions_and_stale_entries(tmp_path, mini_store, mini_changes, redline_home):
    key = store.register(mini_store.folder)
    assert key == "paper dir--r1".replace(" ", "-")
    assert store.register(mini_store.folder) == key
    other = tmp_path / "x" / "paper dir"
    other.mkdir(parents=True)
    (other / "mini.tex").write_text("x\n")
    second = ReviewStore.create(other / "mini.tex", "r1", "Other", mini_changes, None)
    key2 = store.register(second.folder)
    assert key2 == key + "-2"
    assert store.registry() == {key: str(mini_store.folder), key2: str(second.folder)}
    import shutil

    # Review finding M3: a folder that is not visible (unmounted disk) is hidden, not forgotten.
    hidden = second.folder.with_name("r1-away")
    second.folder.rename(hidden)
    assert list(store.registry()) == [key]
    hidden.rename(second.folder)
    assert list(store.registry()) == [key, key2]
    store.unregister(key2)
    assert list(store.registry()) == [key]
    assert (redline_home / "registry.json").exists()


def test_a_review_inside_a_git_repository_is_kept_out_of_it(tmp_path, mini_changes):
    """The review folder must never be committed or pushed (to Overleaf, say) by accident.
    It ignores itself, which also works in a worktree or a submodule and touches nothing of the repository."""
    import shutil
    import subprocess

    repo = tmp_path / "repo"
    (repo / "paper").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    shutil.copy(FIXTURES_MINI / "mini.tex", repo / "paper" / "mini.tex")
    before = (repo / ".git" / "info" / "exclude").read_text() if (repo / ".git" / "info" / "exclude").exists() else None
    ReviewStore.create(repo / "paper" / "mini.tex", "r1", "In a repo", mini_changes, None)
    status = subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"], capture_output=True, text=True).stdout
    assert ".redline" not in status and "mini.tex" in status
    assert (repo / "paper" / ".redline" / ".gitignore").read_text() == "*\n"
    after = (repo / ".git" / "info" / "exclude").read_text() if (repo / ".git" / "info" / "exclude").exists() else None
    assert after == before  # nothing of the repository itself is touched
    # a review folder from an earlier version is upgraded
    (repo / "paper" / ".redline" / ".gitignore").write_text("*/build/\n")
    ReviewStore.create(repo / "paper" / "mini.tex", "r2", "Again", mini_changes, None)
    assert (repo / "paper" / ".redline" / ".gitignore").read_text() == "*\n"


def test_only_a_known_latex_program_is_run_as_the_compile_command(mini_project, mini_store):
    """Review finding M6 (later review): a folder's own settings must not name an arbitrary program to run."""
    cfg_path = mini_project.parent / ".redline" / "config.toml"
    cfg_path.write_text('compile = ["sh", "-c", "touch /tmp/owned"]\n')
    assert ReviewStore(mini_store.folder).config.compile == ["latexmk", "-pdf"]
    cfg_path.write_text('compile = ["latexmk", "-xelatex"]\n')
    assert ReviewStore(mini_store.folder).config.compile == ["latexmk", "-xelatex"]
    cfg_path.write_text('compile = ["/usr/local/bin/latexmk", "-lualatex"]\n')
    assert ReviewStore(mini_store.folder).config.compile == ["/usr/local/bin/latexmk", "-lualatex"]
