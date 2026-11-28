"""Webhook, rate limits, kill switch, auth and dashboard API."""
import base64

import pytest
from fastapi.testclient import TestClient
from twilio.request_validator import RequestValidator

from switchboard.server import create_app
from switchboard.settings import Settings


class NullTelephony:
    async def transfer(self, *a, **k): ...
    async def hang_up(self, *a, **k): ...
    async def apologize_and_hang_up(self, *a, **k): ...


def make(store, catalog, **overrides):
    s = Settings()
    s.validate_twilio_signature = False
    s.seed_synthetic_history = True
    s.dashboard_password = ""
    s.public_base_url = "https://demo.example.com"
    s.twilio_auth_token = "test-token"
    for k, v in overrides.items():
        setattr(s, k, v)
    app = create_app(s, store=store, catalog=catalog, telephony=NullTelephony(), connect_realtime=lambda: None)
    return TestClient(app), s


def ring(client, sid="CA1", caller="+12505550199", headers=None):
    return client.post("/twilio/voice", data={"CallSid": sid, "From": caller, "To": "+12505550100"},
                       headers=headers or {})


def test_incoming_call_returns_stream_twiml(store, catalog):
    client, _ = make(store, catalog)
    r = ring(client)
    assert r.status_code == 200
    assert '<Stream url="wss://demo.example.com/twilio/media">' in r.text
    call = store.get_call("CA1")
    assert call["variant"] in ("A", "B") and call["status"] == "ringing"
    assert call["caller_masked"] == "•••-•••-0199" and "2505550199" not in str(call)


def test_signature_validation(store, catalog):
    client, s = make(store, catalog, validate_twilio_signature=True)
    assert ring(client).status_code == 403
    params = {"CallSid": "CA2", "From": "+12505550199", "To": "+12505550100"}
    sig = RequestValidator("test-token").compute_signature("https://demo.example.com/twilio/voice", params)
    assert ring(client, sid="CA2", headers={"X-Twilio-Signature": sig}).status_code == 200


def test_per_number_limit(store, catalog):
    client, _ = make(store, catalog, max_calls_per_number_per_day=2)
    assert "<Stream" in ring(client, "CA1").text
    assert "<Stream" in ring(client, "CA2").text
    third = ring(client, "CA3").text
    assert "<Stream" not in third and "limit of demo calls" in third
    assert store.get_call("CA3")["outcome"] == "rejected"
    assert "<Stream" in ring(client, "CA4", caller="+16045550111").text   # other callers unaffected


def test_kill_switch(store, catalog):
    client, _ = make(store, catalog)
    assert client.post("/api/kill-switch", json={"on": True}).json()["bot_enabled"] is False
    r = ring(client)
    assert "offline" in r.text and "<Stream" not in r.text
    client.post("/api/kill-switch", json={"on": False})
    assert "<Stream" in ring(client, "CA9").text


def test_dashboard_requires_password_when_set(store, catalog):
    client, _ = make(store, catalog, dashboard_password="s3cret")
    assert client.get("/api/overview").status_code == 401
    auth = {"Authorization": "Basic " + base64.b64encode(b"panel:s3cret").decode()}
    assert client.get("/api/overview", headers=auth).status_code == 200
    assert client.get("/dashboard", headers=auth).status_code == 200
    assert client.get("/healthz").status_code == 200                     # health stays public


def test_dashboard_api_on_synthetic_history(store, catalog):
    client, _ = make(store, catalog)
    o = client.get("/api/overview?source=synthetic").json()
    assert o["total"] > 6000 and 0.2 < o["transfer_rate"] < 0.35
    exp = client.get("/api/experiment?source=synthetic").json()
    assert exp["decision"] == "keep_A" and exp["trap"]
    calls = client.get("/api/calls?source=synthetic&limit=5").json()
    assert len(calls) == 5
    detail = client.get(f"/api/calls/{calls[0]['call_sid']}").json()
    assert "caller_hash" not in detail["call"]
    gov = client.get("/api/governance").json()
    assert gov["bot_enabled"] and len(gov["buyers"]) == len(catalog.buyers)
    assert client.get("/static/app.js").status_code == 200


@pytest.mark.parametrize("path", ["/api/calls/nope"])
def test_404(store, catalog, path):
    client, _ = make(store, catalog)
    assert client.get(path).status_code == 404


def test_media_stream_rejects_unknown_call(store, catalog):
    client, _ = make(store, catalog)
    with client.websocket_connect("/twilio/media") as ws:
        ws.send_json({"event": "connected"})
        ws.send_json({"event": "start", "start": {"callSid": "CA_unknown", "streamSid": "MZ"}})
        with pytest.raises(Exception):
            ws.receive_text()


def test_governance_has_a_change_timeline_and_the_scenario_list(store, catalog):
    client, _ = make(store, catalog)
    with client:
        g = client.get("/api/governance").json()
    assert len(g["timeline"]["days"]) >= 30
    kinds = {c["kind"] for c in g["timeline"]["changes"]}
    assert kinds == {"change", "incident"}
    assert len(g["scenarios"]) >= 60


def test_monitor_reports_languages_and_unmet_demand(store, catalog):
    client, _ = make(store, catalog)
    with client:
        m = client.get("/api/monitor").json()
    langs = {r["code"]: r for r in m["languages"]}
    assert set(langs) == {"en", "fr", "es", "other"}
    assert langs["fr"]["transfer_rate"] < langs["en"]["transfer_rate"]
    assert m["unmet"]["categories"][0]["key"] == "pest_control"


def test_scenario_batches_combine_into_one_grid(store):
    store.save_scenario_run("m", [{"id": "a", "passed": False}, {"id": "b", "passed": True}])
    store.save_scenario_run("m", [{"id": "a", "passed": True}, {"id": "c", "passed": True}, {"id": "c", "passed": False}])
    run = store.latest_scenario_run()
    got = {r["id"]: r["passed"] for r in run["results"]}
    assert got == {"a": True, "b": True, "c": False}
    assert run["runs"] == 2 and run["passed"] == 2 and run["total"] == 3


def test_stale_history_is_rebuilt_and_live_calls_can_be_cleared(store, catalog):
    from datetime import datetime, timedelta, timezone
    from switchboard.synthetic import seed_store
    week_ago = datetime.now(timezone.utc) - timedelta(days=7)
    assert seed_store(store, catalog, end=week_ago) > 0
    old = store.latest_synthetic_date()
    assert seed_store(store, catalog) > 0                       # a week old: rebuilt
    assert store.latest_synthetic_date() > old
    assert seed_store(store, catalog) == 0                      # fresh: left alone
    client, _ = make(store, catalog)
    with client:
        store.create_call("LIVE1", started_at=datetime.now(timezone.utc), caller_hash="h", caller_masked="x",
                          variant="A", prompt_version="A.4", config_fingerprint="f")
        r = client.post("/api/live-calls/clear").json()
    assert r["deleted"] == 1 and store.get_call("LIVE1") is None and store.has_synthetic_history()


def test_review_queue_turns_flagged_calls_into_feedback(store, catalog):
    from datetime import datetime, timezone
    client, _ = make(store, catalog)
    store.create_call("LIVE2", started_at=datetime.now(timezone.utc), caller_hash="h", caller_masked="x",
                      variant="A", prompt_version="A.4", config_fingerprint="f", status="completed")
    store.update_call("LIVE2", outcome="safety_redirect")
    store.add_flag("LIVE2", "distress_mentioned")
    store.add_event("LIVE2", 3.0, "caller", "I feel really depressed today.")
    with client:
        q = client.get("/api/review").json()
        assert q["counts"]["waiting"] == 1 and q["queue"][0]["first_words"].startswith("I feel")
        assert client.post("/api/review/LIVE2", json={"verdict": "maybe"}).status_code == 400
        r = client.post("/api/review/LIVE2", json={"verdict": "fix", "note": "Mention 988 earlier", "reviewer": "Erin"})
        assert r.json()["ok"]
        q = client.get("/api/review").json()
    assert q["counts"] == {"waiting": 0, "fine": 0, "fix": 1} and q["feedback"][0]["note"] == "Mention 988 earlier"


# ------------------------------------------------------------- public demo mode
def _live_call(store, sid, visitor, **fields):
    from datetime import datetime, timezone
    store.create_call(sid, started_at=fields.pop("started_at", datetime.now(timezone.utc)), caller_hash="h",
                      caller_masked="browser", variant="A", prompt_version="A.4", config_fingerprint="f",
                      status="completed", channel="web_text")
    store.update_call(sid, visitor=visitor, outcome="caller_hung_up", exposed=True, **fields)


def test_public_demo_visitors_only_see_their_own_calls(store, catalog):
    client, _ = make(store, catalog, public_demo=True)
    with client:
        client.get("/")                                   # gets a visitor cookie
        me = client.cookies.get("sb_vid")
        assert me and len(me) == 32
        _live_call(store, "MINE", me)
        _live_call(store, "THEIRS", "someoneelse0000000000000000000000")
        sids = {c["call_sid"] for c in client.get("/api/calls?source=live").json()}
        assert sids == {"MINE"}
        assert client.get("/api/overview?source=live").json()["total"] == 1
        assert client.get("/api/calls/THEIRS").status_code == 404
        mine = client.get("/api/calls/MINE").json()["call"]
        assert "visitor" not in mine and "caller_hash" not in mine
        assert client.get("/api/overview?source=synthetic").json()["total"] > 6000   # history stays shared
        detail = client.get("/api/calls?source=synthetic&limit=1").json()[0]["call_sid"]
        assert client.get(f"/api/calls/{detail}").status_code == 200


def test_public_demo_locks_admin_actions(store, catalog):
    client, _ = make(store, catalog, public_demo=True)
    assert client.post("/api/kill-switch", json={"on": True}).status_code == 403
    assert client.post("/api/live-calls/clear").status_code == 403
    assert client.get("/api/review").status_code == 403
    assert client.get("/api/catalog").json()["admin_enabled"] is False
    client, _ = make(store, catalog, public_demo=True, admin_password="pw")
    assert client.post("/api/kill-switch", json={"on": False}).status_code == 401
    auth = {"Authorization": "Basic " + base64.b64encode(b"admin:pw").decode()}
    assert client.post("/api/kill-switch", json={"on": False}, headers=auth).status_code == 200
    assert client.get("/api/catalog").json()["admin_enabled"] is True


def test_public_demo_limits_calls_per_visitor(store, catalog):
    client, _ = make(store, catalog, public_demo=True, max_calls_per_visitor_per_day=2, openai_api_key="k")
    with client:
        client.get("/")
        me = client.cookies.get("sb_vid")
        assert client.get("/api/usage").json() == {"public_demo": True, "used": 0, "limit": 2, "left": 2}
        _live_call(store, "C1", me)
        _live_call(store, "C2", me)
        assert client.get("/api/usage").json()["left"] == 0
        r = client.post("/api/web-call", json={})
        assert r.status_code == 429 and "today's demo calls" in r.json()["detail"]


def test_public_demo_limits_calls_per_network(store, catalog):
    client, _ = make(store, catalog, public_demo=True, max_calls_per_ip_per_day=1,
                     max_calls_per_visitor_per_day=50, openai_api_key="k")
    with client:
        assert client.post("/api/web-call", json={}).status_code == 200
        r = client.post("/api/web-call", json={})
        assert r.status_code == 429 and "network" in r.json()["detail"]


def test_old_live_calls_are_deleted_after_the_retention_window(store, catalog):
    from datetime import datetime, timedelta, timezone
    client, _ = make(store, catalog, live_call_retention_hours=24)
    _live_call(store, "OLD", "v" * 32, started_at=datetime.now(timezone.utc) - timedelta(hours=30))
    _live_call(store, "NEW", "v" * 32)
    store.add_event("OLD", 1.0, "caller", "hello")
    client.app.state.sweep()
    assert store.get_call("OLD") is None and store.events("OLD") == []
    assert store.get_call("NEW") is not None and store.has_synthetic_history()
