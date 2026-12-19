"""Offline verification of one paired run. No requests or login files.

Run python -m ist.verify_run PATH/PREFIX for PREFIX-{options,B0,B1,trace}.json.
Only the workbench exports and IST's tool inputs and results are evidence.
The conversation does not record owner-side choose requests. It records their
observed outcome and the number of actual select/finish calls.
"""
import json
from pathlib import Path
import re
import sys

from ist.gateway import Turn
from ist.live import ORDERS, ROOT, _risk_result, _verified_trace
from ist.reconcile import _match, _unique, verify_options, verify_selection
from ist.transcript import _tool_payload
from validation import compare


_MCP = ("exchange_schedule", "lookup_inventory", "lookup_tooling")
_ALIAS = re.compile(r"(mcp_[a-zA-Z0-9_]{1,96}_)(exchange_schedule|lookup_inventory|lookup_tooling)_[0-9a-f]{8}")
_SOURCES = [("GET /inventory", 200), ("initialize", 200), ("notifications/initialized", 202),
            ("tools/list", 200), ("tools/call", 200)]
_PREREQUISITES = {"search_kb_machina_rules", "machina_risk", "lookup_inventory", "lookup_tooling"}


class VerificationError(ValueError):
    """A fixed check name only, never text from the export."""


def _check(value):
    if not value:
        raise ValueError("inconsistent evidence")


def _invalid_number(_):
    raise ValueError("invalid JSON number")


_DECODER = json.JSONDecoder(object_pairs_hook=_unique, parse_constant=_invalid_number)


def _json(text):
    _check(isinstance(text, str))
    return _DECODER.decode(text.strip())


def _result(row, raw_name, name, params):
    """Read only tool rows. The IST retry failure includes the original arguments."""
    text = row["content"]
    pos = text.find("\n{")
    _check(pos > 0)
    recoverable = name == "exchange_schedule" and params.get("action") in ("take", "offer", "wait")
    if text.startswith("工具执行失败"):
        _check(raw_name in text.splitlines()[0] and recoverable)
        echoed, _ = _DECODER.raw_decode(text[pos + 1:])
        _match(params, echoed, "exchange")
        return None
    _check(text.startswith(("工具 " + raw_name + " 执行完成", "工具 " + raw_name + " 执行成功")))
    data = _json(text[pos + 1:])
    _check(isinstance(data, dict))
    if name not in _MCP:
        if name in ("machina_plan", "machina_risk"):
            _match(params, data["input_data"], "model_input")
        return _tool_payload(row, raw_name, params)
    if data.get("is_error") is True:
        _check(recoverable and not data.get("output_data"))
        return None
    _check(data.get("is_error") is False and not data.get("error"))
    output = data["output_data"]
    _check(isinstance(output, dict))
    _match(output, data["structured_content"], "mcp")
    if "content" in data:
        part, = data["content"]
        _check(part["type"] == "text")
        _match(output, _json(part["text"]), "mcp_text")
    return output


def _calls(rows):
    """Match every function to exactly one result, across completed recovery turns."""
    _check(isinstance(rows, list) and rows)
    pending, aliases = {}, {}
    messages, turns, ids, namespaces, sessions = set(), set(), set(), set(), set()
    finished, turn, last, has_call = True, None, None, False
    for row in rows:
        mid, seq = row["message_id"], row["timeline_seq"]
        _check(isinstance(mid, str) and mid and mid not in messages and row["status"] == "final")
        _check(type(seq) is int and (last is None or seq == last + 1))
        messages.add(mid)
        last = seq
        if row.get("session_id"):
            sessions.add(row["session_id"])
            _check(len(sessions) == 1)
        role = row["role"]
        if role == "user":
            turn = row["turn_id"]
            _check(finished and not pending and turn and turn not in turns)
            turns.add(turn)
            finished = has_call = False
            continue
        _check(not finished and row["turn_id"] == turn)
        if role == "assistant":
            _check(not pending)
            actions = row.get("tool_calls")
            if not actions:
                _check(has_call and row["metadata"].get("is_final_iteration") is True)
                finished = True
                continue
            _check(isinstance(actions, list))
            for action in actions:
                key, fn = action["id"], action["function"]
                _check(key and (turn, key) not in ids)
                ids.add((turn, key))
                raw = fn["name"]
                alias = _ALIAS.fullmatch(raw)
                name = alias[2] if alias else raw
                _check(name in _PREREQUISITES | {"machina_plan", "exchange_schedule"})
                # A select issued in parallel with wait could not know its outcome.
                _check(len(actions) == 1 or name in _PREREQUISITES)
                if name in _MCP:
                    namespaces.add(alias[1] if alias else "")
                    _check(len(namespaces) == 1 and aliases.setdefault(name, raw) == raw)
                params = _json(fn["arguments"])
                _check(isinstance(params, dict))
                pending[key] = (raw, name, params)
            continue
        _check(role == "tool")
        raw, name, params = pending.pop(row["metadata"]["tool_call_id"])
        _check(row["name"] == raw)
        has_call = True
        yield name, params, _result(row, raw, name, params), turn
    _check(finished and not pending and turns)


def _rules(calls):
    hits = [hit for call in calls if call["tool_name"] == "search_kb_machina_rules"
            for hit in call["result"]["hits"]]
    normalized = ["".join(hit.split()) for hit in hits]
    source = (ROOT / "knowledge/rules.txt").read_text(encoding="utf-8")
    sections = [part for part in source.strip().split("\n\n") if part.startswith("MX-")]
    names = [f"MX-0{i}" for i in range(1, 9)]
    _check([part[:5] for part in sections] == names)
    _check(all(any("".join(part.split()) in hit for hit in normalized) for part in sections))
    return names


def _pairing(rows, sample, choice):
    """A failed offer or wait never authorizes selection. Require a fresh chosen response."""
    code = brief = receipt = None
    phase = "new"
    first, second, seen = [], [], set()
    offers = failures = choices = reads = wait_failures = take_failures = 0
    observed = False
    planning_turns = set()
    for name, args, result, turn in _calls(rows):
        _check(phase != "done")
        if not offers:
            planning_turns.add(turn)
        if name != "exchange_schedule":
            call = {"tool_name": name, "arguments": args, "result": result, "status": "completed"}
            stage = args.get("stage") if name == "machina_plan" else None
            if name == "machina_plan":
                _check(seen == _PREREQUISITES)
                for key in ("inventory_json", "tooling_json"):
                    _check(isinstance(_json(args[key]), dict))
            if stage == "select":
                _check(phase == "chosen" and not second)
                second.append(call)
                receipt = result["receipt"]
                phase = "selected"
                continue
            if name in ("lookup_inventory", "lookup_tooling") and phase in ("ready", "offered", "chosen"):
                # A restored IST turn may re-read resources. Validate every copy
                # against the same workbench snapshot before accepting B1.
                first.append(call)
                continue
            _check(phase == "claimed")
            if name != "machina_plan":
                seen.add(name)
            first.append(call)
            if stage == "options":
                brief, phase = result["brief"], "ready"
            continue

        _check(set(args) == {"action", "code", "payload"} and all(type(v) is str for v in args.values()))
        action, payload = args["action"], args["payload"]
        if code is None:
            _check(action == "take" and re.fullmatch("[0-9a-f]{12}", args["code"]))
            code = args["code"]
        _check(args["code"] == code)
        state = result.get("state") if result is not None else None
        if result is not None:
            _check(result.get("code", code) == code)
            _check(not observed or state in ("chosen", "done"))
            _check("choice" not in result or (state == "chosen" and result["choice"] == choice))
            observed = observed or state == "chosen"
        if action == "take":
            reads += 1
            if result is None:
                # The relay may have received the request while the IST client
                # lost its response. Only a successful read of that same code
                # can move the run out of new. No subsequent action is inferred.
                _check(phase == "new" and not payload)
                take_failures += 1
                continue
            _check(not payload and result["case_id"] == sample["case"]["case_id"]
                   and result["notice"] is bool(sample["notice"]))
            if phase in ("new", "claimed", "ready"):
                _check(state == "claimed")
                if phase == "new":
                    phase = "claimed"
            else:
                _check(phase in ("offered", "chosen") and state in ("offered", "chosen"))
                _check(phase != "chosen" or state == "chosen")
            # A state of "chosen" alone never authorizes selecting a strategy.
            continue
        if action == "finish":
            _check(phase == "selected" and payload == receipt and state == "done")
            phase = "done"
            continue
        if action == "offer":
            offers += 1
            # The mailbox permits one identical replay after a lost response.
            # Neither a replay nor a repeated wait counts as another selection.
            _check(phase in ("ready", "offered", "chosen") and payload == brief and offers <= 2)
            phase = "offered"
            if result is None:
                failures += 1
                _check(failures == 1)
                continue
        else:
            reads += 1
            _check(action == "wait" and not payload and phase in ("offered", "chosen"))
            if result is None:
                wait_failures += 1
                phase = "offered"
                continue
        if state == "chosen":
            _check(result.get("choice") == choice)
            choices += 1
            phase = "chosen"
        else:
            _check(state == "offered" and phase == "offered" and not result.get("choice"))
    _check(phase == "done" and choices)
    return first, second, brief, receipt, {
        "offer_attempts": offers, "offer_failures": failures, "wait_failures": wait_failures,
        **({"take_failures": take_failures} if take_failures else {}),
        "recovered": bool(take_failures or failures or wait_failures or len(planning_turns) > 1),
        "planning_resumes": len(planning_turns) - 1,
        "turns": sum(row["role"] == "user" for row in rows),
        "reads": reads, "chosen_observations": choices, "distinct_choices": 1,
        "owner_choose_writes": None, "select_calls": len(second), "finish_calls": 1,
    }


def _metrics(report):
    _check(report["valid"] is True)
    return {key: report["metrics"][key] for key in (
        "makespan", "on_time_count", "order_count", "urgent_delay", "original_delay",
        "change_count", "change_rate", "moved_minutes")}


def verify(options, baseline, selected, rows):
    """Return only values from the checked case, never raw conversation fields."""
    check = "workbench"
    try:
        case, choice = options["case"], selected["strategy"]
        _check(case["case_id"] in ("teacher", "conflict") and choice in ("urgent", "protect", "stable"))
        _check(options["mode"] == "ist_live" and options["status"] == "awaiting_choice")
        _match(options["baseline"], baseline, "baseline")
        _match(baseline, selected["baseline"], "selected_baseline")
        if options["notice"]:
            expected = (ROOT / "knowledge/notice.txt").read_text(encoding="utf-8")
            _check(options["notice"]["source"].split() == expected.split())
        check = "resources"
        _check(len(options["sources"]) == 2)
        for source in options["sources"]:
            _check(source["ist_transport"] == "paired" and source["called"] == "lookup_tooling"
                   and sorted(source["order_ids"]) == list(ORDERS))
            _check(source["protocol"] in ("2025-11-25", "2025-06-18", "2025-03-26"))
            _check(all(type(row["status"]) is int for row in source["calls"])
                   and [(row["method"], row["status"]) for row in source["calls"]] == _SOURCES)

        check = "trace"
        initial, confirmation, brief, receipt, pairing = _pairing(rows, options, choice)
        check = "rules"
        rules = _rules(initial)
        check = "options"
        # In paired mode the exact texts are the offer/finish payloads, not the
        # assistant's conversational summary at the end of the turn.
        result = _verified_trace(Turn(brief, initial), options, "", lambda _: None)
        verified = verify_options(options, result)
        check = "selection"
        output = _verified_trace(Turn(receipt, confirmation), verified, choice, lambda _: None)
        accepted = verify_selection(verified, choice, output)
        _match(accepted, selected, "selection")
        check = "validation"
        comparison = compare(case, baseline, verified["candidates"], case["event"])
        _match(comparison, verified["evaluation"], "evaluation")
        _match(comparison["reports"][choice], selected["report"], "selected_report")
        return {
            "verified": True, "case": case["case_id"], "notice": bool(options["notice"]),
            "knowledge_rules": rules, "late_risk": round(_risk_result("late")["risk"], 4),
            "inventory_orders": len(case["inventory"]), "tooling_operations": len(case["tooling"]),
            "stages": [c["arguments"]["stage"] for c in initial + confirmation
                       if c["tool_name"] == "machina_plan"],
            "pairing": pairing, "selected": choice,
            "B0": _metrics(comparison["baseline"]),
            "candidates": {s: _metrics(comparison["reports"][s]) for s in comparison["nondominated"]},
            "B1": _metrics(accepted["report"]),
        }
    except Exception:
        # Even malformed upstream fields can contain identifiers or raw text.
        raise VerificationError(check) from None


def verify_run(prefix):
    try:
        prefix = Path(prefix).expanduser()
        documents = []
        for suffix in ("options", "B0", "B1", "trace"):
            path = prefix.with_name(prefix.name + "-" + suffix + ".json")
            _check(not path.is_symlink() and path.is_file() and path.stat().st_size <= 32_000_000)
            documents.append(_json(path.read_text(encoding="utf-8")))
    except Exception:
        raise VerificationError("files") from None
    return verify(*documents)


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print(json.dumps({"verified": False, "error": "usage"}))
        return 2
    try:
        summary = verify_run(args[0])
    except VerificationError as exc:
        print(json.dumps({"verified": False, "error": str(exc)}))
        return 1
    print(json.dumps(summary, ensure_ascii=False, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
