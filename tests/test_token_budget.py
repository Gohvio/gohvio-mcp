"""The tool list and a typical call stay inside the token budget in scripts/measure_tokens.py."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("measure_tokens", ROOT / "scripts" / "measure_tokens.py")
measure = importlib.util.module_from_spec(spec)
spec.loader.exec_module(measure)


def test_tool_list_and_a_typical_call_stay_within_budget(capsys):
    assert measure.main() == 0
    out = capsys.readouterr().out
    assert "tool list" in out and "identify_discrepancies" in out
