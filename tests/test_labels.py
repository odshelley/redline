import pytest

from redline import latex, store as store_mod
from redline.build import build_review
from redline.server import create_app
from redline.service import Service

from test_server import local_client

pytestmark = pytest.mark.latex


@pytest.fixture
def env(mini_store):
    assert build_review(mini_store).status == "ok"
    key = store_mod.register(mini_store.folder)
    return type("Env", (), dict(key=key, client=local_client(create_app(Service())), store=mini_store))


def test_labels_are_read_from_the_aux_file(env):
    labels = latex.labels(env.store.build_dir / "original" / "original.aux")
    assert labels["thm:main"] == {"number": "1.1", "page": 1}
    assert labels["eq:one"] == {"number": "1", "page": 1}
    assert labels["sec:next"]["number"] == "2" and labels["sec:next"]["page"] == 2


def test_labels_with_braces_in_the_number(tmp_path):
    aux = tmp_path / "x.aux"
    aux.write_text("\\newlabel{a}{{\\relax 2.10}{7}{Title {with} braces}{theorem.2.10}{}}\n\\newlabel{b@cref}{{[equation][1][]1}{[1][1][]1}}\n\\newlabel{c}{{3}{12}}\n")
    assert latex.labels(aux) == {"a": {"number": "2.10", "page": 7}, "c": {"number": "3", "page": 12}}
    assert latex.labels(tmp_path / "missing.aux") == {}


def test_label_routes(env):
    labels = env.client.get(f"/api/reviews/{env.key}/labels", params={"view": "changes"}).json()
    assert labels["thm:main"]["number"] == "1.1"
    where = env.client.get(f"/api/reviews/{env.key}/labels/thm:main", params={"view": "changes"}).json()
    assert where["page"] == 1 and where["box"]["w"] > 0 and where["box"]["page"] == 1
    assert env.client.get(f"/api/reviews/{env.key}/labels/nope", params={"view": "changes"}).status_code == 404
    assert env.client.get(f"/api/reviews/{env.key}/labels", params={"view": "nonsense"}).status_code == 404
