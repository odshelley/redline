import json
import threading

import pytest
from fastapi.testclient import TestClient

from redline import store as store_mod
from redline.build import BuildState, ViewState, save_state
from redline.server import create_app, event_stream
from redline.service import Service
from redline.store import ReviewStore


def local_client(app):
    return TestClient(app, base_url="http://127.0.0.1:18700")


class StubBuilder:
    """Stands in for the LaTeX build: records calls, reports success."""

    def __init__(self):
        self.calls = []
        self.forced = []
        self.gate = threading.Event()
        self.gate.set()

    def __call__(self, snapshot, force=False):
        self.forced.append(force)
        self.calls.append([c.status for c in snapshot.changes])
        self.gate.wait(5)
        state = BuildState("ok", "stub", {v: ViewState(True, f"{v}/{v}.pdf") for v in ("original", "changes", "proposed")})
        save_state(snapshot, state)
        return state, {}


@pytest.fixture
def env(mini_store):
    key = store_mod.register(mini_store.folder)
    save_state(mini_store, BuildState("ok", "old", {}))
    builder = StubBuilder()
    service = Service(builder=builder)
    client = local_client(create_app(service))
    return type("Env", (), dict(key=key, builder=builder, service=service, client=client, store=mini_store))


def test_list_shows_the_review_with_counts(env):
    data = env.client.get("/api/reviews").json()
    assert len(data) == 1
    r = data[0]
    assert r["key"] == env.key and r["title"] == "Mini review"
    assert r["counts"]["proposed"] == 4 and r["counts"]["approved"] == 0
    assert r["project"] == "paper dir" and r["main"].endswith("mini.tex")


def test_detail_has_changes_build_and_regions(env):
    d = env.client.get(f"/api/reviews/{env.key}").json()
    assert [c["id"] for c in d["changes"]] == ["A1", "A2", "A3", "A4"]
    assert d["build"]["status"] == "ok" and d["regions"] == {}
    assert d["drift"] is False and d["review"]["title"] == "Mini review"


def test_unknown_review_is_404(env):
    assert env.client.get("/api/reviews/nope").status_code == 404


def test_approve_persists_and_does_not_rebuild(env):
    r = env.client.post(f"/api/reviews/{env.key}/changes/A1/decision", json={"status": "approved"})
    assert r.status_code == 200 and r.json()["status"] == "approved"
    assert ReviewStore(env.store.folder).change("A1").status == "approved"
    env.service.wait_idle(env.key)
    assert env.builder.calls == []
    events = [json.loads(line) for line in (env.store.folder / "events.jsonl").read_text().splitlines()]
    assert events[-1]["type"] == "decision" and events[-1]["change"] == "A1" and events[-1]["status"] == "approved"


def test_reject_rebuilds_once_with_the_new_status(env):
    env.client.post(f"/api/reviews/{env.key}/changes/A2/decision", json={"status": "rejected"})
    env.service.wait_idle(env.key)
    assert env.builder.calls == [["proposed", "rejected", "proposed", "proposed"]]


def test_decision_during_a_build_is_kept_and_triggers_one_more_build(env):
    env.builder.gate.clear()
    env.client.post(f"/api/reviews/{env.key}/changes/A1/decision", json={"status": "rejected"})
    env.client.post(f"/api/reviews/{env.key}/changes/A2/decision", json={"status": "rejected"})
    env.client.post(f"/api/reviews/{env.key}/changes/A3/decision", json={"status": "approved"})
    env.builder.gate.set()
    env.service.wait_idle(env.key)
    saved = ReviewStore(env.store.folder)
    assert [c.status for c in saved.changes] == ["rejected", "rejected", "approved", "proposed"]
    assert len(env.builder.calls) == 2
    assert env.builder.calls[-1] == ["rejected", "rejected", "approved", "proposed"]


def test_bad_decisions(env):
    url = f"/api/reviews/{env.key}/changes"
    assert env.client.post(f"{url}/nope/decision", json={"status": "approved"}).status_code == 404
    assert env.client.post(f"{url}/A1/decision", json={"status": "applied"}).status_code == 422
    env.store.change("A1").status = "applied"
    env.store.save()
    fresh = local_client(create_app(Service(builder=env.builder)))
    assert fresh.post(f"{url}/A1/decision", json={"status": "rejected"}).status_code == 409


def test_a_new_service_sees_saved_decisions(env):
    env.client.post(f"/api/reviews/{env.key}/changes/A1/decision", json={"status": "approved"})
    fresh = local_client(create_app(Service(builder=StubBuilder())))
    d = fresh.get(f"/api/reviews/{env.key}").json()
    assert d["changes"][0]["status"] == "approved"


def test_stale_running_build_is_reset_and_rebuilt_on_load(mini_store):
    key = store_mod.register(mini_store.folder)
    save_state(mini_store, BuildState("running", "dead", {}))
    builder = StubBuilder()
    service = Service(builder=builder)
    local_client(create_app(service)).get(f"/api/reviews/{key}")
    service.wait_idle(key)
    assert len(builder.calls) == 1


def test_a_review_that_was_never_built_is_built_on_load(mini_store):
    key = store_mod.register(mini_store.folder)
    builder = StubBuilder()
    service = Service(builder=builder)
    local_client(create_app(service)).get(f"/api/reviews/{key}")
    service.wait_idle(key)
    assert len(builder.calls) == 1


def test_conflicts_from_the_build_are_stored(mini_store):
    key = store_mod.register(mini_store.folder)

    def builder(snapshot, force=False):
        state = BuildState("ok", "x", {})
        save_state(snapshot, state)
        return state, {"A4": "edit 1: found 0, expected 1"}

    service = Service(builder=builder)
    client = local_client(create_app(service))
    client.post(f"/api/reviews/{key}/build")
    service.wait_idle(key)
    d = client.get(f"/api/reviews/{key}").json()
    assert d["changes"][3]["conflict"].startswith("edit 1") and d["changes"][0]["conflict"] is None
    assert client.get("/api/reviews").json()[0]["conflicts"] == 1


def test_apply_routes(env):
    env.client.post(f"/api/reviews/{env.key}/changes/A4/decision", json={"status": "approved"})
    p = env.client.get(f"/api/reviews/{env.key}/apply/preview").json()
    assert p == {"applicable": [], "blocked": [{"id": "A4", "reason": p["blocked"][0]["reason"], "depends_on": ["A1"]}], "drift": False}
    out = env.client.post(f"/api/reviews/{env.key}/apply", json={"ids": ["A4"]}).json()
    assert out["ok"] is False and "A4" in out["error"]


def test_rebase_takes_the_current_source_as_base(env):
    env.store.main.write_text(env.store.main.read_text() + "% edited outside\n")
    assert env.client.get(f"/api/reviews/{env.key}").json()["drift"] is True
    assert env.client.post(f"/api/reviews/{env.key}/rebase").status_code == 202
    env.service.wait_idle(env.key)
    assert env.client.get(f"/api/reviews/{env.key}").json()["drift"] is False
    assert ReviewStore(env.store.folder).base_text().endswith("% edited outside\n")
    assert len(env.builder.calls) == 1


def test_pdf_route(env):
    assert env.client.get(f"/api/reviews/{env.key}/pdf/original").status_code == 404
    env.client.post(f"/api/reviews/{env.key}/build")
    env.service.wait_idle(env.key)
    target = env.store.build_dir / "original" / "original.pdf"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"%PDF-1.5 fake")
    r = env.client.get(f"/api/reviews/{env.key}/pdf/original")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf" and r.content == b"%PDF-1.5 fake"
    assert env.client.get(f"/api/reviews/{env.key}/pdf/nonsense").status_code == 404


def test_macros_route_reads_the_paper_and_its_inputs(env):
    macros = env.client.get(f"/api/reviews/{env.key}/macros").json()
    assert macros["\\xib"] == "\\boldsymbol{\\xi}"


def test_events_reach_subscribers_as_server_sent_events(env):
    stream = event_stream(env.service, heartbeat=0.05)
    assert next(stream).startswith(":")
    env.client.post(f"/api/reviews/{env.key}/changes/A1/decision", json={"status": "approved"})
    line = next(stream)
    assert line.startswith("data: ") and line.endswith("\n\n")
    assert json.loads(line[6:]) == {"type": "review", "key": env.key}
    assert next(stream).startswith(":")  # heartbeat when idle
    stream.close()
    assert env.service.subscriber_count() == 0


def test_unknown_paths_get_the_app_and_api_misses_stay_404(env):
    r = env.client.get("/some/page")
    assert r.status_code == 200 and "<html" in r.text.lower()
    assert env.client.get("/api/nope").status_code == 404


def test_requests_for_another_host_are_refused(env):
    """Review finding M8: a page that rebinds its name to this port must not get in."""
    foreign = TestClient(create_app(env.service), base_url="http://evil.example:18700")
    assert foreign.get("/api/reviews").status_code == 400
    assert foreign.get("/").status_code == 400
    assert local_client(create_app(env.service)).get("/api/reviews").status_code == 200
    assert TestClient(create_app(env.service), base_url="http://localhost:18700").get("/api/reviews").status_code == 200


def test_posts_from_another_origin_are_refused(env):
    url = f"/api/reviews/{env.key}/rebase"
    assert env.client.post(url, headers={"Origin": "http://evil.example"}).status_code == 403
    assert env.client.post(url, headers={"Origin": "http://127.0.0.1:18700"}).status_code == 202
    assert env.client.post(url).status_code == 202


def test_an_explicit_rebuild_is_forced_and_a_decision_is_not(env):
    """Review finding I3: the Rebuild button must not be answered from a cache."""
    env.client.post(f"/api/reviews/{env.key}/changes/A2/decision", json={"status": "rejected"})
    env.service.wait_idle(env.key)
    assert env.client.post(f"/api/reviews/{env.key}/build").status_code == 202
    env.service.wait_idle(env.key)
    assert env.builder.forced == [False, True]


def test_the_page_can_report_its_own_errors(env, redline_home):
    r = env.client.post("/api/client-log", json={"message": "TypeError: x is undefined", "where": "panel.js:10", "agent": "Chrome"})
    assert r.status_code == 200
    log = (redline_home / "client.log").read_text()
    assert "TypeError: x is undefined" in log and "panel.js:10" in log
    env.client.post("/api/client-log", json={"message": "y" * 100000})
    assert len((redline_home / "client.log").read_text()) < 10000


def test_a_review_built_by_an_older_version_is_rebuilt_once_on_load(mini_store):
    """Its build folder lacks the line record that passage comments need."""
    key = store_mod.register(mini_store.folder)
    save_state(mini_store, BuildState("ok", "old", {"original": ViewState(True, "original/original.pdf")}))
    builder = StubBuilder()
    service = Service(builder=builder)
    local_client(create_app(service)).get(f"/api/reviews/{key}")
    service.wait_idle(key)
    assert len(builder.calls) == 1
    (mini_store.build_dir / "lines.json").write_text("{}")
    again = Service(builder=builder)
    local_client(create_app(again)).get(f"/api/reviews/{key}")
    again.wait_idle(key)
    assert len(builder.calls) == 1


def test_client_log_lines_cannot_be_forged_and_the_file_is_bounded(env, redline_home):
    """Review finding M8 (later review)."""
    env.client.post("/api/client-log", json={"message": "one\n2026-01-01 forged entry", "where": "a\nb"})
    lines = (redline_home / "client.log").read_text().splitlines()
    assert len(lines) == 1 and "forged entry" in lines[0]
    for _ in range(700):
        env.client.post("/api/client-log", json={"message": "z" * 1900})
    assert (redline_home / "client.log").stat().st_size < 1_200_000
