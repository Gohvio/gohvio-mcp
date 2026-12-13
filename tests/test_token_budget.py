"""The tool list and a typical call stay inside the token budget in scripts/measure_tokens.py.

tiktoken downloads its encoding once and caches it (TIKTOKEN_CACHE_DIR, cached in CI).
Offline with no cache, this test is skipped rather than failed: the budget is still
enforced by the CI step that runs scripts/measure_tokens.py."""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load():
    try:
        spec = importlib.util.spec_from_file_location("measure_tokens", ROOT / "scripts" / "measure_tokens.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except (OSError, ValueError) as e:  # no network and no cached encoding (requests errors are OSError)
        pytest.skip(f"tiktoken encoding unavailable offline ({type(e).__name__})")


def test_tool_list_and_a_typical_call_stay_within_budget(capsys):
    measure = _load()
    assert measure.main() == 0
    out = capsys.readouterr().out
    assert "tool list" in out and "identify_discrepancies" in out
