"""Honest operations (security plan PR 3, 15 Dec 2026): a tool timeout the AI app actually gets, and an
audit line that names the connected app online."""
import json
import os
import string
import time

import anyio
import pytest
from starlette.testclient import TestClient

from gohvio_mcp import online, server as srv
from gohvio_rules.engine import GohvioEngine


# ---------------------------- 3.2 a real tool timeout ----------------------------
def _slow(monkeypatch, seconds):
    def slow_context(self, topic=None):
        return self._run("get_business_context", {"topic": topic},
                         lambda: (time.sleep(seconds), self._base("get_business_context", "ok", "slow"))[1])
    monkeypatch.setattr(GohvioEngine, "get_business_context", slow_context)


def _audit(directory):
    return [json.loads(l) for f in sorted(directory.glob("*.jsonl")) for l in f.read_text().splitlines()]


def test_a_tool_past_its_time_limit_returns_timeout_in_about_the_limit(home, monkeypatch):
    _slow(monkeypatch, 3)
    monkeypatch.setattr(srv, "TOOL_TIMEOUT_S", 1)
    mcp = srv.build(home)

    async def go():
        t0 = time.monotonic()
        r = await mcp.call_tool("get_business_context", {})
        return r, time.monotonic() - t0

    r, took = anyio.run(go)
    assert 0.9 <= took < 1.8, took
    res = r.structured_content
    assert res["status"] == "error" and res["error"]["code"] == "TIMEOUT"
    assert "stopped waiting" in res["summary"] and res["audit_id"]
    line = [x for x in _audit(home / "audit") if x["audit_id"] == res["audit_id"]][0]
    assert line["error"] == "TIMEOUT" and line["tool"] == "get_business_context" and "caller" not in line
    # The abandoned work finishes in the background; its own line says it came after the timeout.
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not any(x.get("after_timeout") for x in _audit(home / "audit")):
        time.sleep(0.1)
    late = [x for x in _audit(home / "audit") if x.get("after_timeout")]
    assert late and late[0]["status"] == "ok"
    # One call, two lines, one call_id: count calls as the lines without after_timeout.
    assert late[0]["call_id"] == line["call_id"] and line["call_id"].startswith("c_")


def _wait_for(directory, test, seconds=5):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and not any(test(x) for x in _audit(directory)):
        time.sleep(0.05)
    return [x for x in _audit(directory) if test(x)]


def test_a_chat_tool_timed_out_before_the_engine_started_keeps_its_name_and_warning(home, monkeypatch):
    # Review round 1 (Dr Strange F2, Prof Xavier): the tool name comes from the server, so a timeout before the
    # engine starts does not log "unknown", and the "may still save" warning does not contradict itself.
    real = GohvioEngine.add_guardrails
    monkeypatch.setattr(GohvioEngine, "add_guardrails", lambda self, text: (time.sleep(1.5), real(self, text))[1])
    monkeypatch.setattr(srv, "TOOL_TIMEOUT_S", 0.5)
    r = anyio.run(lambda: srv.build(home).call_tool("add_guardrails", {"text": "Deals must have an amount"}))
    res = r.structured_content
    assert res["error"]["code"] == "TIMEOUT" and res["tool"] == "add_guardrails"
    assert "Nothing was changed in a source system." in res["summary"] and "any system" not in res["summary"]
    assert "may still finish in the background and save" in res["summary"]
    line = [x for x in _audit(home / "audit") if x["audit_id"] == res["audit_id"]][0]
    assert line["tool"] == "add_guardrails"
    assert _wait_for(home / "audit", lambda x: x.get("after_timeout"))[0]["call_id"] == line["call_id"]


def test_when_the_ai_app_cancels_the_work_is_marked_after_timeout(home, monkeypatch):
    # Review round 1 (Hulk L1): a cancelled call never got TIMEOUT, so its work's own line must say so itself.
    _slow(monkeypatch, 0.6)
    monkeypatch.setattr(srv, "TOOL_TIMEOUT_S", 5)
    mcp = srv.build(home)

    async def go():
        with anyio.move_on_after(0.2):
            await mcp.call_tool("get_business_context", {})
    anyio.run(go)
    late = _wait_for(home / "audit", lambda x: x.get("after_timeout"))
    assert late and late[0]["status"] == "ok" and late[0]["tool"] == "get_business_context"


def test_abandoned_work_is_capped_and_a_busy_call_says_so_at_once(home, monkeypatch):
    # Review round 1 (Hulk M2, Prof Xavier): 200 parallel timeouts left 108 threads. Now at most MAX_RUNNING
    # calls are at work, abandoned ones included; the next one gets BUSY at once, and a slot comes back only
    # when its work really ends.
    import threading
    assert srv.MAX_RUNNING == 8
    monkeypatch.setattr(srv, "_SLOTS", threading.BoundedSemaphore(2))
    _slow(monkeypatch, 1.0)
    monkeypatch.setattr(srv, "TOOL_TIMEOUT_S", 0.2)
    mcp = srv.build(home)

    async def go():
        first = [(await mcp.call_tool("get_business_context", {})).structured_content for _ in range(2)]
        t0 = time.monotonic()
        busy = (await mcp.call_tool("get_business_context", {})).structured_content
        return first, busy, time.monotonic() - t0
    first, busy, took = anyio.run(go)
    assert [f["error"]["code"] for f in first] == ["TIMEOUT", "TIMEOUT"]
    assert busy["error"]["code"] == "BUSY" and took < 0.1 and "was not started" in busy["summary"]
    line = [x for x in _audit(home / "audit") if x["audit_id"] == busy["audit_id"]][0]
    assert line["error"] == "BUSY" and line["tool"] == "get_business_context"
    assert len(_wait_for(home / "audit", lambda x: x.get("after_timeout"))) >= 1
    time.sleep(0.3)  # both abandoned calls have ended and freed their slots
    _slow(monkeypatch, 0)
    assert anyio.run(lambda: mcp.call_tool("get_business_context", {})).structured_content["status"] == "ok"


def test_a_tool_inside_its_time_limit_is_unchanged(home, monkeypatch):
    _slow(monkeypatch, 0)
    monkeypatch.setattr(srv, "TOOL_TIMEOUT_S", 1)
    r = anyio.run(lambda: srv.build(home).call_tool("get_business_context", {}))
    assert r.structured_content["status"] == "ok"
    assert not any(x.get("after_timeout") or x.get("error") == "TIMEOUT" for x in _audit(home / "audit"))


# ---------------------- 3.3 the audit names the connected app ----------------------
def test_with_state_dir_set_the_audit_goes_there(home, tmp_path, monkeypatch):
    monkeypatch.setenv("GOHVIO_MCP_STATE_DIR", str(tmp_path / "vol"))
    r = anyio.run(lambda: srv.build(home).call_tool("get_data_dictionary", {}))
    assert r.structured_content["audit_id"]
    assert _audit(tmp_path / "vol" / "audit")
    assert not (home / "audit").exists() or not _audit(home / "audit")


def test_without_state_dir_stdio_audit_stays_in_the_installation(home, monkeypatch):
    monkeypatch.delenv("GOHVIO_MCP_STATE_DIR", raising=False)
    for name in [k for k in os.environ if k.endswith("_STATE_DIR")]:  # the new name and the old one
        monkeypatch.delenv(name)
    anyio.run(lambda: srv.build(home).call_tool("get_data_dictionary", {}))
    lines = _audit(home / "audit")
    assert lines and all("caller" not in x for x in lines)


KEY = string.ascii_letters[:40]  # 40 different characters, made up, as in test_online.py
BASE = "http://localhost:8765"
REDIRECT = "https://chatgpt.com/connector_platform_oauth_redirect"
HDRS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}


def _rpc(text):
    """A JSON-RPC reply, sent as JSON or as one server-sent event."""
    if text.lstrip().startswith("{"):
        return json.loads(text)
    return json.loads(next(l[5:] for l in text.splitlines() if l.startswith("data:")))


def test_online_the_audit_line_names_the_connected_app(home, tmp_path, monkeypatch):
    monkeypatch.setattr(online, "WRONG_KEY_DELAY", 0)
    monkeypatch.setenv("GOHVIO_MCP_STATE_DIR", str(tmp_path / "vol"))
    import test_online as t
    auth = online.OwnerAuth(KEY, BASE, tmp_path / "vol")
    app = srv.build(home, owner_auth=auth).streamable_http_app()
    with TestClient(app, base_url=BASE, follow_redirects=False) as c:
        reg = t._register(c)
        tok, _, _ = t._token(c, reg)
        h = {**HDRS, "authorization": f"Bearer {tok['access_token']}"}
        r = c.post("/mcp", json=t.INIT, headers=h)
        assert r.status_code == 200, r.text
        if r.headers.get("mcp-session-id"):
            h["mcp-session-id"] = r.headers["mcp-session-id"]
        c.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=h)
        r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                 "params": {"name": "get_data_dictionary", "arguments": {}}}, headers=h)
        assert r.status_code == 200, r.text
        audit_id = _rpc(r.text)["result"]["structuredContent"]["audit_id"]
        _slow(monkeypatch, 1.5)
        monkeypatch.setattr(srv, "TOOL_TIMEOUT_S", 0.5)
        r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                 "params": {"name": "get_business_context", "arguments": {}}}, headers=h)
        assert _rpc(r.text)["result"]["structuredContent"]["error"]["code"] == "TIMEOUT"
    line = [x for x in _audit(tmp_path / "vol" / "audit") if x["audit_id"] == audit_id][0]
    assert line["caller"] == {"client_id": reg["client_id"], "client_name": "Test app"}
    assert KEY not in json.dumps(line) and tok["access_token"] not in json.dumps(line)
    # Review round 1 (Prof Xavier): a TIMEOUT line online names the app too.
    timeout = [x for x in _audit(tmp_path / "vol" / "audit") if x.get("error") == "TIMEOUT"][0]
    assert timeout["caller"] == line["caller"] and timeout["tool"] == "get_business_context"


def test_online_a_call_with_no_app_found_is_logged_as_unattributed(home, tmp_path, monkeypatch):
    # Review round 1 (Vision): online, a line without a caller would look like a stdio line. It says so instead.
    auth = online.OwnerAuth(KEY, BASE, tmp_path / "vol")
    anyio.run(lambda: srv.build(home, owner_auth=auth).call_tool("get_data_dictionary", {}))
    lines = _audit(home / "audit")
    assert lines and all(x["caller"] == {"client_id": None} for x in lines)


def test_a_call_cancelled_before_its_work_began_frees_its_slot_and_writes_no_line(home, monkeypatch):
    # Review round 2 (Prof Xavier M3): the branch where the work never began had no test.
    import threading
    monkeypatch.setattr(srv, "_SLOTS", threading.BoundedSemaphore(srv.MAX_RUNNING))  # free of earlier tests' work
    _slow(monkeypatch, 0)
    mcp = srv.build(home)

    async def go():
        for _ in range(5):
            with anyio.move_on_after(0):
                await mcp.call_tool("get_business_context", {})
    anyio.run(go)
    time.sleep(0.2)
    assert srv._SLOTS._value == srv.MAX_RUNNING
    assert not [x for x in _audit(home / "audit") if x.get("after_timeout")]


def test_online_a_definitions_resource_read_is_attributed_like_a_tool_call(home, tmp_path):
    # Review round 2 (Prof Xavier H1): resource reads wrote lines with no caller and no call_id, so online they
    # looked like stdio lines.
    auth = online.OwnerAuth(KEY, BASE, tmp_path / "vol")
    mcp = srv.build(home, owner_auth=auth)
    anyio.run(lambda: mcp.read_resource("gohvio://definitions"))
    anyio.run(lambda: mcp.read_resource("gohvio://definitions/ARR"))
    lines = [x for x in _audit(home / "audit") if x["tool"] == "get_data_dictionary"]
    assert len(lines) == 2
    assert all(x["caller"] == {"client_id": None} and x["call_id"].startswith("c_") for x in lines)


def test_stdio_a_definitions_resource_read_has_a_call_id_and_no_caller(home):
    anyio.run(lambda: srv.build(home).read_resource("gohvio://definitions"))
    lines = [x for x in _audit(home / "audit") if x["tool"] == "get_data_dictionary"]
    assert lines and all("caller" not in x and x["call_id"].startswith("c_") for x in lines)
