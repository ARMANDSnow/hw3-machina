"""Build classroom replays exclusively from the six pinned, redacted IST runs.

The digest binds the five public JSON documents in each release, including the
otherwise anonymous service log. It checks integrity against this source tree,
not a platform signature. New archives require separate review before pinning.
"""
from collections import Counter
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import re

from ist.reconcile import _match, _replay
from validation import compare
from workflow import adopt


_RUNS = {
    "teacher": ("附件原例", {"urgent": "teacher-control-recovered"}),
    "conflict": ("交期冲突", {"urgent": "conflict-urgent", "protect": "conflict-protect",
                          "stable": "conflict-stable"}),
    "notice": ("维护通知", {"urgent": "teacher-maintenance"}),
    "combined": ("交期冲突与维护", {"protect": "conflict-maintenance-protect-recovered"}),
}
_DIGESTS = {
    "teacher-control-recovered": "86a17597fee8693eabac4ed2bec838fb490e85df990b7f01ccf54e62366ae744",
    "teacher-maintenance": "292fdf8b1cb6e7171b55a5d2edad94333faa73944a06ad71a7d8788e7da93461",
    "conflict-urgent": "1d05830f4fe48e1e8618868f9c0421b64f9ab1851e961d708d37de056a138852",
    "conflict-protect": "33778df245ea1bb9d7f3f33bf7430c837c10de09c93c02a4fca24b65f716cc5a",
    "conflict-stable": "5235865e445328ab5f30dbd2fb721ff055b4a8cfd047523fdafb6e901e03e7a6",
    "conflict-maintenance-protect-recovered": "338ba55005d34935d7d5e6917298c55b411d2d704eda341982eadcf7043e9c96",
}
_NAMES = ("options", "B0", "B1", "checks")
_METRICS = ("makespan", "on_time_count", "order_count", "urgent_delay", "original_delay",
            "change_count", "change_rate", "moved_minutes")
_PRIVATE = re.compile(
    r"(?i)https?://|/(?:Users|home)/|authorization|bearer\s|token|api[_-]?key|password|secret|cookie|"
    r"(?:user|message|turn|session|tool_call)_id|x-machina-owner|tool_calls|raw_response|"
    r'"(?:owner|headers|transcript|prompt)"\s*:|\bsk-[a-z0-9_-]{8,}|(?<![a-f0-9.])[a-f0-9]{12,}'
)


def _check(condition):
    if not condition:
        raise ValueError("回放证据不一致")


def _unique(pairs):
    data = dict(pairs)
    _check(len(data) == len(pairs))
    return data


def _canonical(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


def _read(path):
    _check(not path.is_symlink() and path.is_file() and path.stat().st_size <= 131072)
    doc = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique)
    _check(isinstance(doc, dict))
    return doc


def _bundle(root, name):
    folder = root / name
    _check(not root.is_symlink() and not folder.is_symlink() and folder.is_dir())
    _check({f.name for f in folder.iterdir() if f.name != ".DS_Store"} == {n + ".json" for n in _NAMES})
    bundle = {key: _read(folder / (key + ".json")) for key in _NAMES}
    bundle["service"] = _read(root / (name + "-service.json"))
    canonical = _canonical(bundle)
    _check(not _PRIVATE.search(canonical))
    _check(sha256(canonical.encode("utf-8")).hexdigest() == _DIGESTS[name])
    return bundle


def _writes(service):
    """Service writes and assistant observations are separate counts."""
    _check(service["basis"] == "single_active_pair_in_window" and service["time_zone"] == "UTC")
    transitions = {
        "open": (("new",), "open"), "take": (("open", "claimed"), "claimed"),
        "offer": (("claimed", "offered"), "offered"), "choose": (("offered",), "chosen"),
        "finish": (("chosen",), "done"), "close": (("done",), "closed"),
    }
    state, times, counts = "new", [], Counter()
    for item in service["events"]:
        _check(item.keys() == {"time", "action", "state"})
        stamp = datetime.fromisoformat(item["time"])
        _check(stamp.utcoffset() == timedelta(0) and (not times or stamp > times[-1]))
        times.append(stamp)
        action = item["action"]
        if action == "wait":
            _check(state in ("offered", "chosen"))
        else:
            previous, following = transitions[action]
            _check(state in previous)
            state = following
        _check(item["state"] == state)
        counts[action] += 1
    _check(state == "closed" and times[-1] - times[0] <= timedelta(minutes=15))
    _check(counts["choose"] == counts["finish"] == 1)
    for field, action in (("successful_choice_writes", "choose"), ("successful_finish_writes", "finish")):
        _match(counts[action], service[field], field)
    return counts["choose"], counts["finish"]


def _metrics(report):
    _check(report["valid"] is True)
    return {k: report["metrics"][k] for k in _METRICS}


def _proof(bundle, key, strategy):
    data, old, new, checks = (bundle[name] for name in _NAMES)
    case = data["case"]
    _check(case["case_id"] == ("conflict" if key in ("conflict", "combined") else "teacher"))
    _check(data["mode"] == "ist_live" and data["status"] == "awaiting_choice")
    _check(bool(data["notice"]) == (key in ("notice", "combined")))
    _check(all(s["ist_transport"] == "paired" and s["called"] == "lookup_tooling" for s in data["sources"]))
    # Rebuild material readiness and scheduling, then independently audit the stored plans.
    fresh, _ = _replay(data)
    _match({**fresh, "mode": "ist_live"}, data, "options")
    _match(data["baseline"], old, "B0")
    # The dispatcher checks strategies in this order when merging duplicate plans.
    plans = {s: data["candidates"][s] for s in ("urgent", "protect", "stable")}
    review = compare(case, old, plans, case["event"])
    _match(review, data["evaluation"], "evaluation")
    _match(adopt(data, strategy), new, "B1")
    _match(review["reports"][strategy], new["report"], "selected")
    choices, finishes = _writes(bundle["service"])
    pairing = checks["pairing"]
    _check(type(pairing["turns"]) is int and pairing["turns"] > pairing["planning_resumes"] >= 0)
    _check(pairing["recovered"] is bool(pairing["planning_resumes"] or pairing.get("take_failures") or pairing["offer_failures"]
                                        or pairing["wait_failures"]))
    _check(pairing["owner_choose_writes"] is None and pairing["chosen_observations"] >= 1)
    _match(choices, pairing["distinct_choices"], "distinct_choices")
    _match(choices, pairing["select_calls"], "select_calls")
    _match(finishes, pairing["finish_calls"], "finish_calls")
    expected = {
        "verified": True, "case": case["case_id"], "notice": key in ("notice", "combined"),
        "knowledge_rules": [f"MX-{i:02}" for i in range(1, 9)], "late_risk": 0.9401,
        "inventory_orders": len(case["inventory"]), "tooling_operations": len(case["tooling"]),
        "stages": ["inspect", "stock", "prepare", "full", "options", "select"],
        "pairing": pairing, "selected": strategy, "B0": _metrics(review["baseline"]),
        "candidates": {s: _metrics(review["reports"][s]) for s in review["nondominated"]},
        "B1": _metrics(review["reports"][strategy]), "scope": "ist_live_paired", "dispatch": False,
    }
    _match(expected, checks, "checks")
    return {"rules": checks["knowledge_rules"], "risk": checks["late_risk"],
            "turns": pairing["turns"], "recovered": pairing["recovered"],
            "inventory_orders": checks["inventory_orders"], "tooling_operations": checks["tooling_operations"],
            "choice_writes": choices, "finish_writes": finishes}


def archives(root: Path):
    """Return the verified classroom records. Omit raw evidence and unobserved adoptions."""
    result = {}
    for key, (label, runs) in _RUNS.items():
        options, proofs = None, {}
        for strategy, name in runs.items():
            try:
                bundle = _bundle(Path(root), name)
                proofs[strategy] = _proof(bundle, key, strategy)
                if options is None:
                    options = bundle["options"]
                else:
                    _check(_canonical(options) == _canonical(bundle["options"]))
            except (ValueError, TypeError, OSError, LookupError, AttributeError, RecursionError, OverflowError):
                raise ValueError(f"{label}（{strategy}）历史记录未通过核验") from None
        result[key] = {"file": label, "data": options, "proofs": proofs}
    return result
