"""Approvals by a person, not the AI app (Hulk's plan PR 2; Emily D1 = A, 15 Dec 2026).

Online, approve_guardrails (and removing an approved rule) only returns a one-time link to /approve.
There a person enters the owner key and their name; the decision is bound to a fingerprint of the
exact rules shown. Stdio keeps chat approval; every guardrail list says how each rule was approved."""
import json
from urllib.parse import parse_qs, urlparse

import pytest
from starlette.testclient import TestClient

from gohvio_mcp import online
from gohvio_mcp.server import build
from gohvio_rules import chat_guardrails as cg
from gohvio_rules.chat_guardrails import ChatGuardrails
from gohvio_rules.engine import GohvioEngine
from test_online import BASE, HDRS, INIT, KEY, _register, _token

RULE = "Every account must have a country"
SCRIPT_RULE = "rules:\n  - rule_id: acme_x\n    name: \"<b onmouseover=x>Bold</b>\"\n    object: account\n" \
              "    column: industry\n    operator: is_not_null\n"


class Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t


@pytest.fixture(autouse=True)
def no_delay(monkeypatch):
    monkeypatch.setattr(online, "WRONG_KEY_DELAY", 0)
    monkeypatch.delenv(online.REDIRECT_HOSTS_SETTING, raising=False)


@pytest.fixture
def site(home, tmp_path):
    clock = Clock()
    chat = ChatGuardrails(tmp_path / "chat", volume=True, online=True, now=clock)
    auth = online.OwnerAuth(KEY, BASE, tmp_path / "state")
    mcp = build(home, owner_auth=auth, chat=chat)
    with TestClient(mcp.streamable_http_app(), base_url=BASE, follow_redirects=False) as c:
        yield c, GohvioEngine(home, chat=chat), chat, clock


def _token_of(link_url: str) -> str:
    return parse_qs(urlparse(link_url).query)["link"][0]


def _draft(eng, text=RULE):
    return [g["rule_id"] for g in eng.add_guardrails(text).data["guardrails"]]


def _link(eng, ids, tool="approve"):
    r = (eng.approve_guardrails(ids, "Dana") if tool == "approve" else eng.remove_guardrails(ids))
    assert r.status == "needs_clarification" and r.approval.required, r.summary
    url = r.data["approval_link"]
    assert url.startswith(BASE + "/approve?link=") and url in r.summary and r.data["fingerprint"]
    return url, r


def _post(c, url, key=KEY, name="Dana Finance", fingerprint=None, **headers):
    page = c.get(url)
    fp = fingerprint if fingerprint is not None else page.text.split('name="fingerprint" value="')[1].split('"')[0]
    return c.post("/approve", data={"link": _token_of(url), "fingerprint": fp, "name": name, "key": key},
                  headers=headers)


def _status(chat, rid):
    return next(e for e in chat.entries() if e["rule_id"] == rid)


# ---------------------------------------------------------------- 2.1 approve online
def test_online_the_tool_alone_approves_nothing_and_returns_a_link(site):
    c, eng, chat, _ = site
    ids = _draft(eng)
    url, r = _link(eng, ids)
    assert _status(chat, ids[0])["status"] == "draft"
    assert chat.approved_rules() == []
    assert "Nothing is approved yet" in r.summary and r.data["guardrails"][0]["approved_how"] == ""


def test_online_approve_over_mcp_is_wired_to_the_page(site):
    """Through the real online server: a signed-in app calls approve_guardrails and gets a link, not an approval."""
    c, eng, chat, _ = site
    ids = _draft(eng)
    tok, _, _ = _token(c, _register(c))
    h = {**HDRS, "authorization": f"Bearer {tok['access_token']}"}
    init = c.post("/mcp", json=INIT, headers=h)
    h["mcp-session-id"] = init.headers["mcp-session-id"]
    c.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=h)
    r = c.post("/mcp", headers=h, json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
        "name": "approve_guardrails", "arguments": {"rule_ids": ids, "approved_by": "Dana"}}})
    body = json.loads(next(l[5:] for l in r.text.splitlines() if l.startswith("data:")))
    result = body["result"]["structuredContent"]
    assert result["data"]["approval_link"].startswith(BASE + "/approve?link=")
    assert _status(chat, ids[0])["status"] == "draft"


def test_the_page_shows_the_exact_rules_and_fingerprint_escaped(site):
    c, eng, chat, _ = site
    ids = _draft(eng, SCRIPT_RULE)
    url, r = _link(eng, ids)
    page = c.get(url)
    assert page.status_code == 200
    assert "default-src 'none'" in page.headers["content-security-policy"]
    assert page.headers["cache-control"] == "no-store" and page.headers["x-frame-options"] == "DENY"
    assert r.data["fingerprint"] in page.text and "acme_x" in page.text
    assert cg.describe(_status(chat, "acme_x")["rule"]) in page.text
    assert "<b onmouseover" not in page.text and "&lt;b onmouseover=x&gt;" in page.text
    assert 'name="key"' in page.text and 'name="name"' in page.text and 'method="post"' in page.text
    assert "<pre" in page.text and "operator: is_not_null" in page.text  # the full rule, in Gohvio's format
    assert f"Only enter your owner key on a page at {BASE}" in page.text
    assert r.data["fingerprint"][:16] in page.text and r.data["fingerprint"][:16] in r.summary
    assert f"Only enter your owner key on a page at {BASE}." in r.summary


def test_the_page_shows_a_duplicate_rules_exact_text(site):
    """Hulk: a duplicate rule's one-liner said "every record must have None None None"."""
    c, eng, chat, _ = site
    dup = json.dumps({"rules": [{"rule_id": "x_dup", "name": "Dup", "object": "account", "rule_type": "duplicate",
                                 "key_columns": ["domain", "name"], "severity": "warning"}]})
    ids = _draft(eng, dup)
    page = c.get(_link(eng, ids)[0]).text
    assert "None" not in page and "no two records may share domain and name" in page
    assert "rule_type: duplicate" in page and "- domain" in page and "severity: warning" in page


def test_the_page_lists_the_owners_own_sentence_first(site):
    c, eng, chat, _ = site
    page = c.get(_link(eng, _draft(eng))[0]).text
    assert page.index(RULE) < page.index("Read as:") and "severity: error" in page and "(error)" not in page


def test_a_wrong_key_is_refused_and_three_end_the_link(site):
    c, eng, chat, _ = site
    ids = _draft(eng)
    url, _ = _link(eng, ids)
    for i in range(2):
        r = _post(c, url, key=f"wrong-{i}" * 8)
        assert r.status_code == 200 and "not right" in r.text
    r = _post(c, url, key="third-wrong" * 4)
    assert r.status_code == 400 and "Too many wrong" in r.text
    assert c.get(url).status_code == 400  # spent, even for the right key
    assert _status(chat, ids[0])["status"] == "draft"


def test_the_right_key_and_a_name_approve_once_with_name_hash_and_time(site):
    c, eng, chat, clock = site
    ids = _draft(eng)
    url, r = _link(eng, ids)
    done = _post(c, url, name="  Dana   Finance ")
    assert done.status_code == 200 and "approved with the owner key by" in done.text
    e = _status(chat, ids[0])
    assert e["status"] == "approved" and e["approved_by"] == "Dana Finance" and e["approved_how"] == "owner_key"
    assert e["approval_fingerprint"] == r.data["fingerprint"] and e["approved_at"] == int(clock.t)
    rows = [g for g in eng.get_business_context().data["guardrails"] if g["rule_id"] == ids[0]]
    assert rows == [{**rows[0], "origin": "chat", "approved_by": "Dana Finance",
                     "approved_how": "approved with the owner key"}]
    assert _post(c, url, fingerprint=r.data["fingerprint"]).status_code == 400  # single use
    audit = "".join(p.read_text() for p in (eng.inst.home / "audit").glob("*.jsonl"))
    lines = [json.loads(l) for p in (eng.inst.home / "audit").glob("*.jsonl") for l in p.read_text().splitlines()]
    page = [l for l in lines if l.get("tool") == "owner_page_approve"]
    assert page and page[-1]["decision"] == {"rule_ids": ids, "fingerprint": r.data["fingerprint"]}
    assert _token_of(url) not in audit
    assert "Tell your AI app it's done" in done.text or "Tell your AI app it&#x27;s done" in done.text


def test_rules_changed_after_the_link_was_made_are_refused(site):
    c, eng, chat, _ = site
    ids = _draft(eng)
    url, r = _link(eng, ids)
    data = json.loads(chat.path.read_text())
    data["entries"][0]["rule"]["severity"] = "warning"  # anything that changes what was shown
    chat.path.write_text(json.dumps(data))
    assert c.get(url).status_code == 409
    refused = _post(c, url, fingerprint=r.data["fingerprint"])
    assert refused.status_code == 409 and "changed" in refused.text
    assert _status(chat, ids[0])["status"] == "draft"


def _yaml_rule(rid, column):
    return f"rules:\n  - rule_id: {rid}\n    name: Y\n    object: account\n    column: {column}\n    operator: is_not_null\n"


def test_a_rule_removed_and_added_back_after_the_link_is_refused(site):
    c, eng, chat, _ = site
    ids = _draft(eng) + _draft(eng, _yaml_rule("acme_y", "industry"))
    url, r = _link(eng, ids)
    eng.remove_guardrails([ids[1]])  # a draft: removed in the chat, which changes what the link showed
    assert c.get(url).status_code == 409
    assert _draft(eng, _yaml_rule("acme_y", "country")) == [ids[1]]  # same id back, a different rule
    assert c.get(url).status_code == 409
    assert _post(c, url, fingerprint=r.data["fingerprint"]).status_code == 409
    assert chat.approved_rules() == []


def test_parallel_wrong_keys_each_use_a_try_so_the_right_key_then_is_refused(site, monkeypatch):
    """Hulk P4: a wrong key is counted before the delay, so guesses sent at once cannot outrun the limit."""
    import anyio
    import httpx
    c, eng, chat, _ = site
    ids = _draft(eng)
    url, r = _link(eng, ids)
    monkeypatch.setattr(online, "WRONG_KEY_DELAY", 0.3)
    form = {"link": _token_of(url), "fingerprint": r.data["fingerprint"], "name": "Dana Finance"}

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=c.app), base_url=BASE) as ac:
            async with anyio.create_task_group() as tg:
                for i in range(10):
                    tg.start_soon(lambda k: ac.post("/approve", data={**form, "key": k}), f"wrong-{i:02d}" * 4)
                await anyio.sleep(0.1)  # the wrong keys are all waiting out their delay: now the right one
                return await ac.post("/approve", data={**form, "key": KEY})

    right = anyio.run(go)
    assert right.status_code == 400
    assert _status(chat, ids[0])["status"] == "draft" and chat.approved_rules() == []


def test_a_fingerprint_edited_in_the_form_is_refused(site):
    c, eng, chat, _ = site
    ids = _draft(eng)
    url, _ = _link(eng, ids)
    assert _post(c, url, fingerprint="0" * 64).status_code == 409
    assert _post(c, url, fingerprint="é").status_code == 400  # the link was used up by the refused try
    assert _status(chat, ids[0])["status"] == "draft"


def test_links_expire_after_15_minutes(site):
    c, eng, chat, clock = site
    ids = _draft(eng)
    url, _ = _link(eng, ids)
    clock.t += cg.LINK_TTL + 1
    assert c.get(url).status_code == 400
    assert _post(c, url, fingerprint="x").status_code == 400
    assert _status(chat, ids[0])["status"] == "draft"


@pytest.mark.parametrize("name", ["", "   ", "Claude", "ChatGPT", "the assistant"])
def test_the_page_needs_a_persons_name_and_keeps_the_link(site, name):
    c, eng, chat, _ = site
    ids = _draft(eng)
    url, _ = _link(eng, ids)
    r = _post(c, url, name=name)
    assert r.status_code == 200 and "not a name" in r.text
    assert _post(c, url).status_code == 200  # still works with a real name
    assert _status(chat, ids[0])["status"] == "approved"


def test_a_post_from_another_site_is_refused(site):
    c, eng, chat, _ = site
    ids = _draft(eng)
    url, _ = _link(eng, ids)
    assert _post(c, url, origin="https://evil.example").status_code == 403
    assert _post(c, url, **{"sec-fetch-site": "cross-site"}).status_code == 403
    assert _post(c, url, origin=BASE).status_code == 200


def test_get_never_changes_anything(site):
    c, eng, chat, _ = site
    ids = _draft(eng)
    url, _ = _link(eng, ids)
    for _ in range(3):
        c.get(url)
    assert _status(chat, ids[0])["status"] == "draft"
    assert c.get("/approve").status_code == 400


def test_link_tokens_are_saved_only_as_hashes(site):
    c, eng, chat, _ = site
    url, _ = _link(eng, _draft(eng))
    saved = chat.links_path.read_text()
    assert _token_of(url) not in saved and cg._token_hash(_token_of(url)) in saved
    assert oct(chat.links_path.stat().st_mode & 0o777) == "0o600"


def test_already_approved_rules_get_no_link(site):
    c, eng, chat, _ = site
    ids = _draft(eng)
    _post(c, _link(eng, ids)[0])
    again = eng.approve_guardrails(ids, "Dana")
    assert "approval_link" not in again.data and "already approved" in again.summary
    assert again.versions is not None
    assert eng.approve_guardrails(["chat_nope"], "Dana").questions


def test_the_chat_cannot_approve_on_an_online_server(site):
    _, eng, chat, _ = site
    ids = _draft(eng)
    with pytest.raises(cg.ChatGuardrailError):
        chat.approve(ids, "Dana")
    assert _status(chat, ids[0])["status"] == "draft"


# ---------------------------------------------------------------- 2.2 remove online
def test_removing_only_approved_rules_does_not_say_0_drafts_removed(site):
    c, eng, chat, _ = site
    keep = _draft(eng)
    _post(c, _link(eng, keep)[0])
    _, r = _link(eng, keep, tool="remove")
    assert "0 draft" not in r.summary and r.data["removed"] == []


def test_online_removing_a_draft_stays_in_the_chat(site):
    _, eng, chat, _ = site
    ids = _draft(eng)
    r = eng.remove_guardrails(ids)
    assert r.status == "ok" and r.data["removed"] == ids and "approval_link" not in r.data
    assert chat.entries() == []


def test_online_removing_an_approved_rule_returns_a_link_and_removes_nothing(site):
    c, eng, chat, _ = site
    keep = _draft(eng)
    _post(c, _link(eng, keep)[0])
    draft = _draft(eng, "Every deal must have an amount above 0")
    url, r = _link(eng, keep + draft, tool="remove")
    assert r.data["removed"] == draft and "1 draft guardrail(s) removed" in r.summary
    assert [e["rule_id"] for e in chat.entries()] == keep and _status(chat, keep[0])["status"] == "approved"
    page = c.get(url)
    assert "Remove 1 guardrail" in page.text and "approved with the owner key" in page.text
    assert _post(c, url, key="nope-" * 8).status_code == 200 and chat.entries()  # wrong key: still there
    done = _post(c, url, name="Sam Ops")
    assert done.status_code == 200 and "removed with the owner key by" in done.text
    audit = "".join(p.read_text() for p in (eng.inst.home / "audit").glob("*.jsonl"))
    assert '"owner_page_remove"' in audit
    assert chat.entries() == [] and chat.approved_rules() == []


# ---------------------------------------------------------------- 2.3 stdio: unchanged, but says how
def test_stdio_approves_in_chat_and_says_so_everywhere(home, tmp_path, accounts):
    chat = ChatGuardrails(tmp_path / "local", volume=False, online=False)
    eng = GohvioEngine(home, chat=chat)
    ids = _draft(eng)
    ok = eng.approve_guardrails(ids, "Dana")
    assert ok.status == "ok" and ok.data["guardrails"][0]["approved_how"] == "approved in chat"
    assert "approval_link" not in ok.data
    ctx = eng.get_business_context().data["guardrails"]
    assert all(g["approved_how"] for g in ctx)
    assert {g["approved_how"] for g in ctx if g["origin"] == "chat"} == {"approved in chat"}
    assert {g["approved_how"] for g in ctx if g["origin"] != "chat"} == {"in business/guardrails.yaml"}
    checked = eng.check_guardrails(list(accounts)).data["guardrails"]
    assert checked and all(g["approved_how"] for g in checked)
    found = eng.identify_discrepancies(*accounts).data["guardrails"]
    assert any(g["rule_id"] == ids[0] and g["approved_how"] == "approved in chat" for g in found)
    assert eng.remove_guardrails(ids).data["removed"] == ids  # an approved rule: removed in the chat, as before
    assert not chat.links_path.exists()


def test_approvals_saved_before_this_version_read_as_approved_in_chat(home, tmp_path):
    chat = ChatGuardrails(tmp_path / "old", volume=True, online=True)
    eng = GohvioEngine(home, chat=chat)
    ids = _draft(eng)
    eng.approve_guardrails(ids, "Dana")
    data = json.loads(chat.path.read_text())
    data["entries"][0].pop("approved_how")
    chat.path.write_text(json.dumps(data))
    row = [g for g in eng.get_business_context().data["guardrails"] if g["rule_id"] == ids[0]][0]
    assert row["approved_how"] == "approved in chat"
