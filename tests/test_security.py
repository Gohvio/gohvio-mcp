"""Credentials, isolation, untrusted input, audit hygiene and layer precedence."""
import json
import os
import stat
from pathlib import Path

import pytest
import yaml

from gohvio_rules.contracts import SourceRef
from gohvio_rules.instance import Instance, InstanceError, init_home
from gohvio_rules.knowledge import KnowledgeError


def test_a_token_pasted_into_sources_yaml_is_refused(home):
    (home / "sources.yaml").write_text("hubspot:\n  enabled: true\n  credential: {env: pat-na1-abc123}\n")
    with pytest.raises(InstanceError) as e:
        Instance(home)
    assert "NAME" in e.value.message and "pat-na1" not in e.value.message


@pytest.mark.parametrize("bad", ["hubspot:\n  token: abc\n", "hubspot:\n  credential: {value: abc}\n"])
def test_config_has_no_place_for_a_credential_value(home, bad):
    (home / "sources.yaml").write_text(bad)
    with pytest.raises(InstanceError):
        Instance(home)


def _hubspot_factory(token: str, status: int):
    import httpx
    from gohvio_connectors.hubspot import HubSpot
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.method, req.url.path, req.headers.get("authorization")))
        return httpx.Response(status, json={"results": []})

    def factory(system: str):
        assert system == "hubspot"
        return HubSpot(token, transport=httpx.MockTransport(handler))

    return factory, seen


def test_credentials_come_from_env_and_are_never_returned(home, monkeypatch):
    token = "pat-secret-value-123"
    monkeypatch.setenv("GOHVIO_HUBSPOT_TOKEN", token)
    (home / "sources.yaml").write_text("hubspot:\n  enabled: true\n  credential: {env: GOHVIO_HUBSPOT_TOKEN}\n")
    factory, seen = _hubspot_factory(token, 200)
    from gohvio_rules.engine import GohvioEngine
    r = GohvioEngine(home, factory).get_connected_sources()
    blob = r.model_dump_json()
    assert token not in blob
    hub = [s for s in r.data["sources"] if s["system"] == "hubspot"][0]
    assert hub["credential_found"] is True and hub["credential_location"] == "environment variable GOHVIO_HUBSPOT_TOKEN"
    assert hub["read_check"]["status"] == "ready" and hub["read_check"]["checked"] is True
    assert seen and seen[0][0] == "GET" and seen[0][2] == f"Bearer {token}"
    assert "hubspot: ready" in r.summary
    salesforce = [s for s in r.data["sources"] if s["system"] == "salesforce"][0]
    assert salesforce["read_check"]["checked"] is False and salesforce["read_check"]["status"] == "unverified"


def test_a_failed_read_check_is_not_called_ready(home, monkeypatch):
    token = "pat-secret-value-123"
    monkeypatch.setenv("GOHVIO_HUBSPOT_TOKEN", token)
    (home / "sources.yaml").write_text("hubspot:\n  enabled: true\n  credential: {env: GOHVIO_HUBSPOT_TOKEN}\n")
    factory, seen = _hubspot_factory(token, 401)
    from gohvio_rules.engine import GohvioEngine
    r = GohvioEngine(home, factory).get_connected_sources()
    assert token not in r.model_dump_json()
    hub = [s for s in r.data["sources"] if s["system"] == "hubspot"][0]
    assert seen and seen[0][0] == "GET"
    assert hub["read_check"]["status"] == "not_ready" and hub["read_check"]["code"] == "PERMISSION_DENIED"
    assert r.status == "partial" and "hubspot: not ready" in r.summary and "hubspot: ready" not in r.summary


def test_without_a_credential_the_crm_is_unverified_and_not_contacted(engine):
    r = engine.get_connected_sources()
    for system in ("hubspot", "salesforce"):
        row = next(s for s in r.data["sources"] if s["system"] == system)
        assert row["credential_found"] is False
        label = {"hubspot": "HubSpot", "salesforce": "Salesforce"}[system]
        assert row["read_check"] == {"status": "unverified", "checked": False, "reachable": None,
                                      "detail": f"{label} is off in sources.yaml, so this server did not contact it."}
    assert "unverified" in r.summary and "ready (" not in r.summary and ".)" not in r.summary


def test_an_enabled_crm_with_no_credential_names_where_it_looked(home, monkeypatch):
    monkeypatch.delenv("GOHVIO_HUBSPOT_TOKEN", raising=False)
    (home / "sources.yaml").write_text("hubspot:\n  enabled: true\n  credential: {env: GOHVIO_HUBSPOT_TOKEN}\n")
    from gohvio_rules.engine import GohvioEngine
    r = GohvioEngine(home).get_connected_sources()
    hub = next(s for s in r.data["sources"] if s["system"] == "hubspot")
    assert hub["read_check"]["detail"] == ("No credential found at environment variable GOHVIO_HUBSPOT_TOKEN, "
                                           "so this server did not contact HubSpot.")


def test_a_non_json_page_is_a_source_error_not_internal(home, monkeypatch):
    import httpx
    from gohvio_connectors.hubspot import HubSpot
    monkeypatch.setenv("GOHVIO_HUBSPOT_TOKEN", "pat-x")
    (home / "sources.yaml").write_text("hubspot:\n  enabled: true\n  credential: {env: GOHVIO_HUBSPOT_TOKEN}\n")
    sso = httpx.MockTransport(lambda req: httpx.Response(200, text="<html>Sign in to your proxy</html>"))
    from gohvio_rules.engine import GohvioEngine
    r = GohvioEngine(home, lambda system: HubSpot("pat-x", transport=sso)).get_connected_sources()
    hub = next(s for s in r.data["sources"] if s["system"] == "hubspot")
    assert r.status == "partial" and hub["read_check"]["status"] == "not_ready"
    assert hub["read_check"]["code"] == "SOURCE_ERROR"


def test_only_get_connected_sources_contacts_the_crm(home, monkeypatch):
    from gohvio_rules.contracts import SourceRef, WorkflowInput
    token = "pat-secret-value-123"
    monkeypatch.setenv("GOHVIO_HUBSPOT_TOKEN", token)
    (home / "sources.yaml").write_text("hubspot:\n  enabled: true\n  credential: {env: GOHVIO_HUBSPOT_TOKEN}\n")
    factory, seen = _hubspot_factory(token, 200)
    from gohvio_rules.engine import GohvioEngine
    e = GohvioEngine(home, factory)
    r = e.draft_workflow(WorkflowInput(name="Weekly check", objective="Find gaps weekly", kind="discrepancy_check", terms=[],
                                       sources=[SourceRef(system="hubspot", object="account"),
                                                SourceRef(system="file", object="account", path="x.csv")]))
    assert seen == []
    assert any("hubspot is configured but unverified" in q for q in r.questions)
    assert not any("not connected" in q for q in r.questions)


def test_files_outside_the_installation_are_refused(engine):
    for path in ("/etc/passwd", str(Path(__file__)), "../../demo/data/../../pyproject.toml"):
        r = engine.identify_discrepancies(SourceRef(system="file", object="account", path=path),
                                          SourceRef(system="file", object="account", path=path))
        assert r.status == "error" and r.error.code in ("PATH_NOT_ALLOWED", "INVALID_INPUT")


def test_installations_are_separate_and_owner_only(tmp_path):
    a = init_home(tmp_path / "a", "business-a")
    b = init_home(tmp_path / "b", "business-b")
    assert stat.S_IMODE(os.stat(a).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(a / "sources.yaml").st_mode) == 0o600
    ia, ib = Instance(a), Instance(b)
    assert ia.tenant["instance"] == "business-a" and ib.tenant["instance"] == "business-b"
    assert all(str(b) not in str(p) for p in ia.allowed_roots())


def test_audit_has_versions_but_no_values_or_secrets(engine, home, accounts, monkeypatch):
    monkeypatch.setenv("GOHVIO_SALESFORCE_TOKEN", "sf-secret-zzz")
    engine.identify_discrepancies(*accounts)
    engine.identify_discrepancies(SourceRef(system="records", object="account",
                                            records=[{"Domain": "company01.example", "Note": "secret-note"}]),
                                  accounts[1])
    lines = [json.loads(l) for f in (home / "audit").glob("*.jsonl") for l in f.read_text().splitlines()]
    assert len(lines) == 2 and all(l["versions"]["community"] for l in lines)
    text = "\n".join(json.dumps(l) for l in lines)
    for leaked in ("company05.example", "secret-note", "sf-secret-zzz", "Healthcare"):
        assert leaked not in text
    assert lines[1]["input_shape"]["source_a"] == "dict"


def test_unknown_keys_in_business_rules_are_refused_in_plain_words(home):
    d = yaml.safe_load((home / "business/definitions.yaml").read_text())
    d["terms"][0]["override_safety"] = True
    (home / "business/definitions.yaml").write_text(yaml.safe_dump(d))
    from gohvio_rules.engine import GohvioEngine
    e = GohvioEngine(home)  # the server still starts, so the user sees the message in their client
    r = e.get_business_context()
    assert r.status == "error" and r.error.code == "CONFIG_INVALID"
    assert '"ARR"' in r.error.message and "override_safety" in r.error.message and "terms.0" not in r.error.message
    # Fixing the file is picked up without a restart.
    d["terms"][0].pop("override_safety")
    (home / "business/definitions.yaml").write_text(yaml.safe_dump(d))
    fixed = e.get_business_context()  # the demo's "Qualified pipeline" has no approver, so Gohvio MCP asks
    assert fixed.error is None and fixed.status == "needs_clarification"


def test_invalid_yaml_names_the_line(home):
    (home / "business/definitions.yaml").write_text("version: 1\nterms:\n  - term: ARR\n   owner: x\n")
    from gohvio_rules.engine import GohvioEngine
    r = GohvioEngine(home).get_data_dictionary()
    assert r.error.code == "CONFIG_INVALID" and "line" in r.error.message


def test_init_refuses_a_folder_with_files_and_never_touches_them(tmp_path):
    existing = tmp_path / "existing"
    (existing / "bin").mkdir(parents=True)
    script = existing / "bin" / "run.sh"
    script.write_text("#!/bin/sh\n"); os.chmod(script, 0o755)
    with pytest.raises(InstanceError):
        init_home(existing, "acme")
    assert stat.S_IMODE(os.stat(script).st_mode) == 0o755


def test_instructions_in_a_record_are_flagged_on_either_side(engine, accounts):
    b, a = accounts  # planted record now on side B
    r = engine.identify_discrepancies(a, b)
    target = next(f for f in r.findings if f.key == "company30.example")
    for res in (engine.investigate_discrepancy(target.id, a, b), engine.propose_resolution(target.id, a, b)):
        assert any(u["field"] == "industry" for u in res.untrusted_content), res.tool
    prop = engine.propose_resolution(target.id, a, b).data["proposal"]
    assert "warning" in prop and prop["executed"] is False


def test_paging_links_to_another_host_are_not_followed():
    import httpx
    from gohvio_connectors.base import ConnectorError
    from gohvio_connectors.salesforce import Salesforce
    sent = []

    def handler(req):
        sent.append(str(req.url))
        if req.url.path == "/services/data/":
            return httpx.Response(200, json=[{"version": "62.0"}])
        return httpx.Response(200, json={"done": False, "nextRecordsUrl": "https://evil.example/steal", "records": []})
    with pytest.raises(ConnectorError):
        Salesforce("TOKEN", "https://demo.my.salesforce.com", transport=httpx.MockTransport(handler)).pull("account")
    assert not any("evil.example" in u for u in sent)


def test_business_definition_beats_community_default(engine):
    # Gohvio's starter playbooks define ARR as booked value; the business's own wins.
    r = engine.kn.term("ARR")
    assert r.layer == "business" and r.term.owner == "Finance (CFO)"
    # A term the business never defined falls back to the community default, labelled.
    cust = engine.kn.term("Customer")
    assert cust is not None and cust.layer == "community_default"


def test_conflicting_business_rules_raise_questions_not_choices(home):
    d = yaml.safe_load((home / "business/definitions.yaml").read_text())
    d["terms"].append({"term": "ARR", "definition": "A second ARR"})
    (home / "business/definitions.yaml").write_text(yaml.safe_dump(d))
    from gohvio_rules.engine import GohvioEngine
    r = GohvioEngine(home).get_business_context()
    assert any("defined twice" in q for q in r.questions)


def test_safety_rules_cannot_be_overridden_and_are_served(engine):
    from gohvio_rules.safety import SAFETY_RULES
    r = engine.get_business_context()
    assert r.data["safety_rules"] == SAFETY_RULES
    assert r.data["precedence"][0].startswith("core safety rules")
