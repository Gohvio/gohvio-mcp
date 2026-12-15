"""Same inputs, same answer: three runs must be byte-identical once the per-run
fields (audit id, pull time) are removed."""
import hashlib
import json

from gohvio_rules.contracts import Period


def _stable(res) -> str:
    d = res.model_dump(mode="json")
    d.pop("audit_id", None)
    for s in d.get("sources", []):
        s.pop("pulled_at", None)
    return hashlib.sha256(json.dumps(d, sort_keys=True).encode()).hexdigest()


def test_identify_is_deterministic(home, accounts):
    from gohvio_rules.engine import GohvioEngine
    hashes = {_stable(GohvioEngine(home).identify_discrepancies(*accounts)) for _ in range(3)}
    assert len(hashes) == 1


def test_reconcile_is_deterministic(home, deals):
    from gohvio_rules.engine import GohvioEngine
    p = Period(start="2026-01-01", end="2026-12-31")
    hashes = {_stable(GohvioEngine(home).reconcile_metrics("ARR", list(deals), p)) for _ in range(3)}
    assert len(hashes) == 1


def test_results_record_versions_for_reproducibility(engine, deals):
    r = engine.reconcile_metrics("ARR", list(deals))
    v = r.versions
    assert v.gohvio_mcp_version and v.community == "2026.12.2" and len(v.core_commit) == 12
    assert v.business_rules.startswith("v3/1#") and v.terms == {"ARR": 2}
