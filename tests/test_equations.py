import pytest

from redline import equations, store as store_mod
from redline.build import build_review
from redline.server import create_app
from redline.service import Service

from test_server import local_client

SOURCE = "\n".join([
    "Text before the display,",                       # 1
    "\\begin{align}",                                  # 2
    "    a &= b, \\label{eq:a} \\\\",                  # 3
    "    c &= d.",                                     # 4
    "\\end{align}",                                    # 5
    "\\begin{equation}\\label{eq:one-line} x = y \\end{equation}",  # 6
    "\\begin{theorem}\\label{thm:t}",                  # 7
    "Statement.",                                      # 8
    "\\end{theorem}",                                  # 9
    "\\begin{equation*}",                              # 10
    "  z = w",                                         # 11
    "\\end{equation*}",                                # 12
    "A line \\label{sec:after} after a display.",      # 13
    "% \\label{eq:commented}",                         # 14
])


def test_environment_lines_are_the_lines_inside_the_display():
    assert equations.environment_lines(SOURCE, "eq:a") == (3, 4)


def test_an_environment_on_one_line_is_that_line():
    assert equations.environment_lines(SOURCE, "eq:one-line") == (6, 6)


def test_labels_outside_display_math_are_not_equations():
    assert equations.environment_lines(SOURCE, "thm:t") is None
    assert equations.environment_lines(SOURCE, "sec:after") is None
    assert equations.environment_lines(SOURCE, "eq:commented") is None
    assert equations.environment_lines(SOURCE, "missing") is None


def test_anchors_map_hyperref_targets_to_labels(tmp_path):
    aux = tmp_path / "x.aux"
    aux.write_text(
        "\\newlabel{eq:main}{{9}{7}{}{equation.25}{}}\n"
        "\\newlabel{thm:a}{{\\relax 2.10}{7}{Title {with} braces}{theorem.2.10}{}}\n"
        "\\newlabel{b@cref}{{[equation][1][]1}{[1][1][]1}}\n"
        "\\newlabel{c}{{3}{12}}\n"
    )
    assert equations.anchors(aux) == {"equation.25": "eq:main", "theorem.2.10": "thm:a"}
    assert equations.anchors(tmp_path / "missing.aux") == {}


@pytest.mark.latex
def test_equation_route_gives_the_box_of_the_display(mini_store):
    assert build_review(mini_store).status == "ok"
    key = store_mod.register(mini_store.folder)
    client = local_client(create_app(Service()))
    got = client.get(f"/api/reviews/{key}/equations/eq:one", params={"view": "proposed"})
    assert got.status_code == 200
    body = got.json()
    assert body["number"] == "1"
    box = body["box"]
    assert box["page"] == 1 and box["w"] > 100
    # Two aligned lines: taller than one line of text.
    assert box["h"] > 20
    assert client.get(f"/api/reviews/{key}/equations/thm:main", params={"view": "proposed"}).status_code == 404
    assert client.get(f"/api/reviews/{key}/equations/nope", params={"view": "proposed"}).status_code == 404
    assert client.get(f"/api/reviews/{key}/anchors", params={"view": "proposed"}).json()["equation.1"] == "eq:one"
