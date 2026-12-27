#!/usr/bin/env python3
"""Turn one blueprint file into a phase-by-phase prompt pack for Claude Code.

  python make_prompts.py my_blueprint.yaml --check     validate only
  python make_prompts.py my_blueprint.yaml             write out/<slug>/PROMPT_PACK.md and out/<slug>/prompts/*.txt
  python make_prompts.py my_blueprint.yaml --out DIR   write somewhere else

This script only fills text templates. It calls no API and runs no generated code.
"""
import argparse
import re
import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    sys.exit("PyYAML is missing. Run: pip install pyyaml")

HERE = Path(__file__).resolve().parent
TEMPLATE_DIR = HERE / "templates"

# Added for you in phases 5-7. A blueprint must not define its own with these names.
RESERVED_TOOLS = {"transfer_to_human", "save_call_summary", "log_call_outcome"}
RESERVED_SHEETS = {"customers", "calls", "handoffs"}
BASE_HANDOFF_REASONS = ["caller_requested", "out_of_scope", "frustrated_caller", "repeated_failure", "tool_error"]
PLACEHOLDER = re.compile(r"\[\[([A-Z0-9_]+)\]\]")
SNAKE = re.compile(r"^[a-z][a-z0-9_]*$")


class BlueprintError(Exception):
    pass


# ---------- loading and checking ----------

def load_blueprint(path: Path) -> dict:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise BlueprintError(f"File not found: {path}")
    except yaml.YAMLError as exc:
        raise BlueprintError(f"{path.name} is not valid YAML ({exc}). "
                             "Tip: a value that contains a colon must be in double quotes.")
    if not isinstance(data, dict):
        raise BlueprintError(f"{path.name} must be a YAML mapping (key: value pairs).")
    return data


def _walk_strings(node, where=""):
    if isinstance(node, str):
        yield where, node
    elif isinstance(node, dict):
        for key, value in node.items():
            yield from _walk_strings(value, f"{where}.{key}" if where else str(key))
    elif isinstance(node, list):
        for i, value in enumerate(node):
            yield from _walk_strings(value, f"{where}[{i}]")


def _need(bp: dict, dotted: str, errors: list):
    node = bp
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node or node[part] in (None, "", []):
            errors.append(f"Missing: {dotted}")
            return None
        node = node[part]
    return node


def check(bp: dict) -> tuple[list, list]:
    """Return (errors, warnings). Errors block generation; warnings do not."""
    errors, warnings = [], []

    for where, text in _walk_strings(bp):
        if "<<" in text or ">>" in text:
            errors.append(f"Still a placeholder in {where}: {text[:60]!r}")
    if errors:
        return errors, warnings  # unfilled form: the rest would only add noise

    for dotted in ("project.slug", "project.workbook", "business.name", "business.domain", "business.record_noun",
                   "business.code_prefix", "business.facts", "business.out_of_scope", "agent.name", "agent.persona",
                   "agent.greeting", "agent.greeting_returning", "problem.statement", "problem.target_users",
                   "requirements", "sheets", "tools", "demo_edge_case", "business_rules", "edge_cases",
                   "escalation.triggers", "memory.caller_key", "memory.caller_key_example", "memory.normalise",
                   "memory.never_store", "memory.fallback_summary_example"):
        _need(bp, dotted, errors)
    if errors:
        return errors, warnings

    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", str(bp["project"]["slug"])):
        errors.append("project.slug must be lowercase letters, digits, - or _ (it becomes a folder name).")
    if not re.fullmatch(r"[A-Z]{2,3}", str(bp["business"]["code_prefix"])):
        errors.append("business.code_prefix must be 2 or 3 capital letters, for example BK.")
    if "{name}" not in str(bp["agent"]["greeting_returning"]):
        errors.append("agent.greeting_returning must contain {name} so the agent can greet a known caller.")

    # sheets
    sheets = bp["sheets"]
    names = [s.get("name") for s in sheets]
    for s in sheets:
        if s.get("role") not in ("reference", "target"):
            errors.append(f"Sheet {s.get('name')!r}: role must be reference or target.")
        if not s.get("columns"):
            errors.append(f"Sheet {s.get('name')!r}: columns are missing.")
        if not s.get("seed"):
            errors.append(f"Sheet {s.get('name')!r}: seed (what fictional rows to generate) is missing.")
        if s.get("name") in RESERVED_SHEETS:
            errors.append(f"Sheet name {s['name']!r} is added for you in a later phase. Use another name.")
    if len(set(names)) != len(names):
        errors.append("Two sheets have the same name.")
    targets = [s["name"] for s in sheets if s.get("role") == "target"]
    if len(targets) != 1:
        errors.append(f"Exactly one sheet must have role: target (found {len(targets)}).")

    # tools
    tools = bp["tools"]
    tool_names = [t.get("name") for t in tools]
    if len(set(tool_names)) != len(tool_names):
        errors.append("Two tools have the same name.")
    for t in tools:
        name = t.get("name")
        if not isinstance(name, str) or not SNAKE.match(name):
            errors.append(f"Tool name {name!r} must be snake_case.")
        if name in RESERVED_TOOLS:
            errors.append(f"Tool {name!r} is added for you in a later phase. Use another name.")
        if t.get("kind") not in ("read", "write"):
            errors.append(f"Tool {name}: kind must be read or write.")
        for key in ("purpose", "when_to_call", "params", "statuses"):
            if not t.get(key):
                errors.append(f"Tool {name}: {key} is missing.")
        if not (t.get("statuses") or {}).get("success"):
            errors.append(f"Tool {name}: statuses.success is missing.")
        for p in t.get("params") or []:
            if not all(k in p for k in ("name", "type", "description")):
                errors.append(f"Tool {name}: every param needs name, type and description.")
        if t.get("sheet") not in names:
            errors.append(f"Tool {name}: sheet {t.get('sheet')!r} is not in sheets.")
        for extra in t.get("also_updates") or []:
            if extra not in names:
                errors.append(f"Tool {name}: also_updates names unknown sheet {extra!r}.")
    reads = [t for t in tools if t.get("kind") == "read"]
    writes = [t for t in tools if t.get("kind") == "write"]
    if not reads:
        errors.append("At least one tool must have kind: read.")
    if not writes:
        errors.append("At least one tool must have kind: write.")
    if targets and writes and not any(t.get("sheet") in targets for t in writes):
        errors.append(f"No write tool writes to the target sheet {targets[0]!r}.")
    for t in writes:
        if t.get("sheet") not in targets and t.get("sheet") in names:
            warnings.append(f"Write tool {t['name']} writes to {t['sheet']!r}, which is not the target sheet.")
        if not t.get("idempotency"):
            warnings.append(f"Write tool {t['name']} has no idempotency rule (a retry could add a second row).")
        if "error" not in (t.get("statuses") or {}):
            warnings.append(f"Write tool {t['name']} has no 'error' status (what the agent sees when the write fails).")
        if "only after" not in str(t.get("when_to_call", "")).lower():
            warnings.append(f"Write tool {t['name']}: when_to_call has no 'Only after ...' trigger.")

    # requirements
    reqs = bp["requirements"]
    if not 1 <= len(reqs) <= 5:
        errors.append(f"Use 1 to 5 requirements (2 or 3 is ideal). Found {len(reqs)}.")
    if len(reqs) > 3:
        warnings.append("More than 3 requirements makes the build long. 2 or 3 is ideal.")
    for r in reqs:
        rid = r.get("id", "?")
        for key in ("title", "intent", "flow", "acceptance", "negative", "tools"):
            if not r.get(key):
                errors.append(f"Requirement {rid}: {key} is missing (needs a flow, an acceptance case and a negative case).")
        for tool in r.get("tools") or []:
            if tool not in tool_names:
                errors.append(f"Requirement {rid} mentions tool {tool!r}, which is not defined in tools.")
    used = {tool for r in reqs for tool in (r.get("tools") or [])}
    for name in tool_names:
        if name not in used:
            warnings.append(f"Tool {name} is not used by any requirement.")

    for e in bp["edge_cases"]:
        if not all(k in e for k in ("what", "hears", "where", "trigger")):
            errors.append("Every edge case needs what, hears, where and trigger.")
            break
    return errors, warnings


# ---------- turning the blueprint into text ----------

def bullets(items) -> str:
    return "\n".join(f"- {i}" for i in items) if items else "- (none)"


def table(headers: list, rows: list) -> str:
    def cell(x):
        return str(x).replace("|", "/").replace("\n", " ")
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    lines += ["| " + " | ".join(cell(c) for c in row) + " |" for row in rows]
    return "\n".join(lines)


def render_tool(t: dict) -> str:
    lines = [f"### {t['name']}  ({t['kind']}, sheet: {t['sheet']})",
             f"Purpose: {t['purpose']}",
             f"When the agent calls it: {t['when_to_call']}", "Parameters:"]
    for p in t["params"]:
        req = "required" if p.get("required", True) else "optional"
        lines.append(f"- {p['name']} ({p['type']}, {req}): {p['description']}")
    lines.append("Result status values (every result is JSON with a `status` field):")
    for status, meaning in t["statuses"].items():
        lines.append(f"- {status}: {meaning}")
    if t.get("also_updates"):
        lines.append("Also updates in the same atomic write: " + ", ".join(t["also_updates"]))
    if t.get("idempotency"):
        lines.append(f"Idempotency: {t['idempotency']}")
    if t.get("rules"):
        lines.append("Rules:")
        lines += [f"- {r}" for r in t["rules"]]
    return "\n".join(lines)


def build_values(bp: dict) -> dict:
    biz, agent, mem, esc = bp["business"], bp["agent"], bp["memory"], bp["escalation"]
    sheets, tools, reqs = bp["sheets"], bp["tools"], bp["requirements"]
    target = next(s for s in sheets if s["role"] == "target")
    refs = [s for s in sheets if s["role"] == "reference"]
    reads = [t for t in tools if t["kind"] == "read"]
    writes = [t for t in tools if t["kind"] == "write"]
    extra_fields = list(mem.get("fields") or [])
    reasons = BASE_HANDOFF_REASONS + [r for r in (esc.get("extra_reasons") or []) if r not in BASE_HANDOFF_REASONS]
    intents = sorted({r["intent"] for r in reqs} | {"info", "other"})

    req_lines = []
    for r in reqs:
        req_lines.append(f"{r['id']}: {r['title']}  (intent: {r['intent']}; tools: {', '.join(r['tools'])})")
        req_lines.append("  Caller journey:")
        req_lines += [f"    {i}. {step}" for i, step in enumerate(r["flow"], 1)]
        req_lines.append("  Acceptance (must be true when it works):")
        req_lines += [f"    - {a}" for a in r["acceptance"]]
        req_lines.append("  Negative (must NOT happen):")
        req_lines += [f"    - {n}" for n in r["negative"]]
        req_lines.append("")

    scenario_lines = []
    for r in reqs:
        for a in r["acceptance"]:
            scenario_lines.append(f"{r['id']} acceptance: {a}")
        for n in r["negative"]:
            scenario_lines.append(f"{r['id']} negative: {n}")

    sheet_rows = [[s["name"], s["role"], ", ".join(s["columns"]), s["seed"]] for s in sheets]
    code = biz["code_prefix"]
    return {
        "SLUG": bp["project"]["slug"],
        "WORKBOOK": bp["project"]["workbook"],
        "ORG": biz["name"],
        "DOMAIN": biz["domain"],
        "RECORD": biz["record_noun"],
        "PREFIX": code,
        "CODE_EXAMPLE": f"{code}301",
        "FACTS": bullets(biz["facts"]),
        "OUT_OF_SCOPE": bullets(biz["out_of_scope"]),
        "AGENT_NAME": agent["name"],
        "PERSONA": agent["persona"],
        "GREETING": agent["greeting"],
        "GREETING_RETURNING": agent["greeting_returning"],
        "SAFETY_RULES": bullets(agent.get("safety_rules") or ["(none given)"]),
        "PROBLEM": bp["problem"]["statement"],
        "TARGET_USERS": bp["problem"]["target_users"],
        "REQUIREMENTS": "\n".join(req_lines).rstrip(),
        "SCENARIO_CASES": bullets(scenario_lines),
        "SHEETS_TABLE": table(["Sheet", "Role", "Columns", "Fictional seed data"], sheet_rows),
        "TARGET_SHEET": target["name"],
        "TARGET_COLUMNS": ", ".join(target["columns"]),
        "REFERENCE_SHEETS": ", ".join(s["name"] for s in refs),
        "DEMO_EDGE_CASE": bp["demo_edge_case"],
        "READ_TOOLS": "\n\n".join(render_tool(t) for t in reads),
        "WRITE_TOOLS": "\n\n".join(render_tool(t) for t in writes),
        "READ_TOOL_NAMES": ", ".join(t["name"] for t in reads),
        "WRITE_TOOL_NAMES": ", ".join(t["name"] for t in writes),
        "ALL_TOOL_NAMES": ", ".join(t["name"] for t in tools),
        "BUSINESS_RULES": bullets(bp["business_rules"]),
        "EDGE_CASE_TABLE": table(["What goes wrong", "What the caller hears", "Where it is handled", "How to trigger it"],
                                 [[e["what"], e["hears"], e["where"], e["trigger"]] for e in bp["edge_cases"]]),
        "ESCALATION_TRIGGERS": bullets(esc["triggers"]),
        "HANDOFF_REASONS": ", ".join(reasons),
        "CALLER_KEY": mem["caller_key"],
        "CALLER_KEY_EXAMPLE": str(mem["caller_key_example"]),
        "NORMALISE": mem["normalise"],
        "MEMORY_REMEMBER": bullets(mem.get("remember") or ["name", "one-sentence summary of the last call"]),
        "MEMORY_FIELDS": ", ".join(extra_fields) if extra_fields else "(none beyond name and summary)",
        "CUSTOMERS_COLUMNS": ", ".join(["caller_id", "name", "last_summary"] + extra_fields + ["call_count", "last_call_at"]),
        "NEVER_STORE": bullets(mem["never_store"]),
        "FALLBACK_SUMMARY_EXAMPLE": mem["fallback_summary_example"],
        "INTENTS": ", ".join(intents),
        "CLOSING_RULES": ("Run the tests and show me the results. Do not claim anything works until you have run it. "
                          "Verify every Deepgram message shape against developers.deepgram.com/docs/voice-agent before "
                          "coding it, and tell me anything you could not verify. Keep the code short and readable, "
                          "with comments that explain WHY. Everything stays a simulation with fictional data."),
    }


# ---------- templates ----------

def parse_template(path: Path) -> dict:
    """Header lines (KEY: value, DONE_WHEN: then '- item' lines), a line with only ---, then the prompt body."""
    head, sep, body = path.read_text(encoding="utf-8").partition("\n---\n")
    if not sep:
        raise BlueprintError(f"{path.name}: no '---' line between header and body.")
    meta, done = {}, []
    in_done = False
    for line in head.splitlines():
        if line.startswith("DONE_WHEN:"):
            in_done = True
        elif in_done and line.startswith("- "):
            done.append(line[2:])
        elif ":" in line:
            in_done = False
            key, _, value = line.partition(":")
            meta[key.strip()] = value.strip()
    meta["DONE_WHEN"] = done
    meta["body"] = body.strip() + "\n"
    return meta


def fill(text: str, values: dict, source: str) -> str:
    unknown = sorted({m for m in PLACEHOLDER.findall(text) if m not in values})
    if unknown:
        raise BlueprintError(f"{source} uses unknown placeholder(s): {', '.join('[[' + u + ']]' for u in unknown)}")
    return PLACEHOLDER.sub(lambda m: values[m.group(1)], text)


def generate(bp: dict, out_root: Path) -> Path:
    values = build_values(bp)
    out = out_root / bp["project"]["slug"]
    (out / "prompts").mkdir(parents=True, exist_ok=True)
    templates = sorted(TEMPLATE_DIR.glob("[0-9][0-9]_*.md"))
    if not templates:
        raise BlueprintError(f"No templates found in {TEMPLATE_DIR}")

    pack = [f"# Prompt pack: {values['ORG']} ({values['DOMAIN']})", "",
            f"Generated from the blueprint for **{values['SLUG']}**. In an empty folder, start Claude Code, paste the "
            "master prompt once, then ONE phase prompt at a time. After each phase run its checks, then "
            "`git commit` and `git tag phase-N` before moving on.", "", "| Step | Prompt file |", "|---|---|"]
    sections = []
    for path in templates:
        meta = parse_template(path)
        title = fill(meta["TITLE"], values, path.name)
        body = fill(meta["body"], values, path.name)
        txt_name = path.stem + ".txt"
        (out / "prompts" / txt_name).write_text(body, encoding="utf-8")
        pack.append(f"| {title} | `prompts/{txt_name}` |")
        done = "\n".join(f"- [ ] {fill(d, values, path.name)}" for d in meta["DONE_WHEN"])
        sections.append(f"\n---\n\n## {title}\n\n**Teaches:** {fill(meta.get('TEACHES', ''), values, path.name)}\n\n"
                        f"**Demo:** {fill(meta.get('DEMO', ''), values, path.name)}\n\n**Done when:**\n{done}\n\n"
                        f"**Prompt** (also in `prompts/{txt_name}`):\n\n````text\n{body}````\n")
    (out / "PROMPT_PACK.md").write_text("\n".join(pack) + "\n" + "".join(sections), encoding="utf-8")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("blueprint", type=Path)
    ap.add_argument("--check", action="store_true", help="validate the blueprint and stop")
    ap.add_argument("--out", type=Path, default=HERE / "out", help="output folder (default: ./out)")
    args = ap.parse_args(argv)
    try:
        bp = load_blueprint(args.blueprint)
        errors, warnings = check(bp)
        for w in warnings:
            print(f"WARN  {w}")
        if errors:
            for e in errors:
                print(f"ERROR {e}")
            print(f"\n{len(errors)} problem(s). Fix them and run again.")
            return 1
        print("Blueprint OK")
        if args.check:
            return 0
        out = generate(bp, args.out)
    except BlueprintError as exc:
        print(f"ERROR {exc}")
        return 1
    print(f"Wrote {out / 'PROMPT_PACK.md'} and {len(list((out / 'prompts').glob('*.txt')))} prompt files in {out / 'prompts'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
