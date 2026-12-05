import pytest

from redline.importer import load_changes


def test_json_list(mini_changes):
    assert [c.id for c in mini_changes] == ["A1", "A2", "A3", "A4"]
    assert mini_changes[3].edits[0].regex is True and mini_changes[3].edits[0].count == 1
    assert mini_changes[0].status == "proposed"


def test_python_changes_file(tmp_path):
    p = tmp_path / "changes.py"
    p.write_text(
        "CHANGES = []\n"
        "def ch(id, group, where, why, edits):\n"
        "    CHANGES.append(dict(id=id, group=group, where=where, why=why, edits=edits))\n"
        "ch('F1', 'fix', 'Opening', 'why one', [(r'old \\alpha', r'new \\alpha')])\n"
        "ch('F14', 'fix', 'Notation', 'why two', [('REGEX:(?<!goria_)random-bridge', 'random bridge', 9), ('x', 'y', 3)])\n"
    )
    changes = load_changes(p)
    assert [c.id for c in changes] == ["F1", "F14"]
    assert changes[0].kind == "fix" and changes[0].where == "Opening"
    assert changes[0].edits[0].old == r"old \alpha" and changes[0].edits[0].count == 1
    e = changes[1].edits[0]
    assert (e.old, e.new, e.count, e.regex) == ("(?<!goria_)random-bridge", "random bridge", 9, True)
    assert changes[1].edits[1].count == 3 and changes[1].edits[1].regex is False


def test_rejects_duplicate_ids(tmp_path):
    p = tmp_path / "c.json"
    p.write_text('[{"id": "A", "edits": []}, {"id": "A", "edits": []}]')
    with pytest.raises(ValueError):
        load_changes(p)
