"""The commit-msg trailers. The hook and CI both call scripts/commit_trailers.py."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("commit_trailers", ROOT / "scripts" / "commit_trailers.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def _msg(**extra: str) -> str:
    base = {
        "Owner": "Emily Goh",
        "Objective": "Record the rule.",
        "Expected-Output": "A commit without the trailers is rejected.",
        "Boundaries": "Does not rewrite older commits.",
        "Escalation": "none",
    }
    base.update(extra)
    lines = ["chore: require commit trailers", "", "The hook and CI share one checker.", ""]
    lines += [f"{key}: {value}" for key, value in base.items()]
    return "\n".join(lines) + "\n"


def test_a_complete_message_passes():
    assert mod.problems(_msg()) == []


def test_missing_trailers_are_named():
    text = "fix: something\n\nNo trailers here.\n"
    bad = mod.problems(text)
    assert bad and "Owner" in bad[0] and "Escalation" in bad[0]


def test_escalation_is_none_or_emily_goh():
    assert mod.problems(_msg(**{"Escalation": "Emily Goh"})) == []
    assert any("Escalation" in item for item in mod.problems(_msg(**{"Escalation": "later"})))


def test_an_agent_co_author_needs_an_agent_trailer():
    text = _msg() + "Co-Authored-By: Grok 4.7 <noreply@x.ai>\n"
    assert any("Agent" in item for item in mod.problems(text))
    assert mod.problems(text + "Agent: Grok 4.7\n") == []


def test_a_human_co_author_does_not_need_an_agent_trailer():
    text = _msg() + "Co-Authored-By: Ada Lovelace <ada@example.com>\n"
    assert mod.problems(text) == []
