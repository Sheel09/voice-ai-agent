"""Offline tests for the prompt generator. Run: python -m pytest tests -q"""
import copy
import re
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import make_prompts as mp  # noqa: E402

EXAMPLES = ["blueprint.clinic.yaml", "blueprint.helpdesk.yaml"]


def load(name):
    return yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", EXAMPLES)
def test_examples_are_valid_without_warnings(name):
    assert mp.check(load(name)) == ([], [])


def test_blank_template_is_rejected():
    errors, _ = mp.check(load("blueprint.template.yaml"))
    assert errors and all("placeholder" in e for e in errors)


@pytest.mark.parametrize("name", EXAMPLES)
def test_generation_leaves_no_placeholders(name, tmp_path):
    out = mp.generate(load(name), tmp_path)
    files = sorted((out / "prompts").glob("*.txt"))
    assert len(files) == 9 and files[0].name == "00_master.txt"
    for f in files:
        text = f.read_text(encoding="utf-8")
        assert not mp.PLACEHOLDER.search(text), f.name
        assert "<<" not in text
    assert (out / "PROMPT_PACK.md").read_text(encoding="utf-8").count("**Done when:**") == 9


def test_committed_examples_are_up_to_date(tmp_path):
    for name in EXAMPLES:
        bp = load(name)
        fresh = mp.generate(bp, tmp_path)
        committed = ROOT / "examples" / bp["project"]["slug"]
        assert (fresh / "PROMPT_PACK.md").read_text() == (committed / "PROMPT_PACK.md").read_text(), \
            "run: python make_prompts.py blueprint.<name>.yaml --out examples"


def broken(edit):
    bp = copy.deepcopy(load("blueprint.clinic.yaml"))
    edit(bp)
    return mp.check(bp)[0]


def test_unknown_tool_in_requirement():
    assert any("not defined" in e for e in broken(lambda b: b["requirements"][0]["tools"].append("nope")))


def test_needs_exactly_one_target_sheet():
    assert any("Exactly one" in e for e in broken(lambda b: b["sheets"][0].update(role="target")))


def test_needs_a_write_tool():
    assert any("kind: write" in e for e in broken(lambda b: b.update(tools=[t for t in b["tools"] if t["kind"] == "read"])))


def test_reserved_names_rejected():
    assert any("added for you" in e for e in broken(lambda b: b["tools"][0].update(name="transfer_to_human")))
    assert any("added for you" in e for e in broken(lambda b: b["sheets"][0].update(name="calls")))


def test_tool_needs_success_status():
    assert any("statuses.success" in e for e in broken(lambda b: b["tools"][0]["statuses"].pop("success")))


def test_requirement_needs_negative_case():
    assert any("negative" in e for e in broken(lambda b: b["requirements"][0].update(negative=[])))


def test_returning_greeting_needs_name_slot():
    assert any("{name}" in e for e in broken(lambda b: b["agent"].update(greeting_returning="Welcome back")))


def test_missing_idempotency_only_warns():
    bp = load("blueprint.clinic.yaml")
    bp["tools"][2].pop("idempotency")
    errors, warnings = mp.check(bp)
    assert not errors and any("idempotency" in w for w in warnings)


def test_unknown_placeholder_in_template_is_an_error():
    with pytest.raises(mp.BlueprintError):
        mp.fill("hello [[NOT_A_THING]]", {"A": "b"}, "x.md")


def test_bad_yaml_gives_a_friendly_error(tmp_path):
    f = tmp_path / "bad.yaml"
    f.write_text("a: b: c\n")
    with pytest.raises(mp.BlueprintError, match="double quotes"):
        mp.load_blueprint(f)
