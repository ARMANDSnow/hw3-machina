"""Validate the redacted release without loading IST, a model, or a web server."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from web import replay


ROOT = Path(__file__).resolve().parents[1] / "outputs" / "live"
EXPECTED = {
    "teacher": {"urgent": ("teacher-control-recovered", 2, True)},
    "conflict": {"urgent": ("conflict-urgent", 2, False), "protect": ("conflict-protect", 2, False),
                 "stable": ("conflict-stable", 1, False)},
    "notice": {"urgent": ("teacher-maintenance", 1, False)},
    "combined": {"protect": ("conflict-maintenance-protect-recovered", 3, True)},
}


def replace_text(path, text):
    original = Path.read_text

    def reader(current, *args, **kwargs):
        return text if current == path else original(current, *args, **kwargs)

    return patch.object(Path, "read_text", reader)


class ReplayTests(unittest.TestCase):
    def test_only_the_six_selected_historical_adoptions_have_proofs(self):
        with patch.object(replay, "compare", wraps=replay.compare) as compare, \
                patch.object(replay, "adopt", wraps=replay.adopt) as adopt:
            result = replay.archives(ROOT)
        self.assertEqual(compare.call_count, 6)
        self.assertEqual(adopt.call_count, 6)
        self.assertEqual(result.keys(), EXPECTED.keys())
        for key, choices in EXPECTED.items():
            record = result[key]
            self.assertEqual(set(record), {"file", "data", "proofs"})
            self.assertRegex(record["file"], r"^[\u4e00-\u9fff]+$")
            self.assertEqual(record["proofs"].keys(), choices.keys())
            for choice, (folder, turns, recovered) in choices.items():
                with self.subTest(case=key, choice=choice):
                    original = json.loads((ROOT / folder / "options.json").read_text(encoding="utf-8"))
                    self.assertEqual(record["data"], original)
                    self.assertEqual(record["proofs"][choice], {
                        "rules": [f"MX-0{i}" for i in range(1, 9)], "risk": 0.9401, "turns": turns,
                        "recovered": recovered, "inventory_orders": 4, "tooling_operations": 7,
                        "choice_writes": 1, "finish_writes": 1,
                    })
        self.assertIsNone(result["teacher"]["data"]["notice"])
        self.assertEqual(result["notice"]["data"]["notice"]["notice_id"], "MX-N01")
        combined = result["combined"]
        self.assertEqual(combined["data"]["recommendation"]["strategy"], "urgent")
        self.assertEqual(set(combined["proofs"]), {"protect"})
        public = json.dumps(result, ensure_ascii=False)
        for field in ("planning_resumes", "owner_choose_writes", "time_zone", "events", "transcript",
                      "tool_call_id", "session_id", "user_id", "https://", str(ROOT)):
            self.assertNotIn(field, public)

    def test_no_other_files_are_loaded_and_reordering_json_keys_is_harmless(self):
        allowed = set()
        for group in EXPECTED.values():
            for folder, _, _ in group.values():
                allowed.add(ROOT / (folder + "-service.json"))
                allowed.update(ROOT / folder / name for name in ("options.json", "checks.json", "B0.json", "B1.json"))
        expected = replay.archives(ROOT)
        original = Path.read_text
        reads = []

        def read(path, *args, **kwargs):
            self.assertIn(path, allowed)
            reads.append(path)
            return json.dumps(json.loads(original(path, *args, **kwargs)), sort_keys=True)

        with patch.object(Path, "read_text", read):
            self.assertEqual(replay.archives(ROOT), expected)
        self.assertCountEqual(reads, allowed)

    def test_service_logs_with_identical_action_histories_cannot_be_swapped(self):
        source = ROOT / "conflict-urgent-service.json"
        other = ROOT / "conflict-protect-service.json"
        first, second = [json.loads(p.read_text(encoding="utf-8")) for p in (source, other)]
        self.assertEqual([(e["action"], e["state"]) for e in first["events"]],
                         [(e["action"], e["state"]) for e in second["events"]])
        self.assertNotEqual(first, second)
        with replace_text(source, json.dumps(second)), self.assertRaises(ValueError):
            replay.archives(ROOT)

    def test_each_published_document_is_pinned_and_errors_hide_payloads(self):
        folder = ROOT / "teacher-control-recovered"
        for path in [folder / k for k in ("options.json", "B0.json", "B1.json", "checks.json")] + [
                ROOT / "teacher-control-recovered-service.json"]:
            changed = json.loads(path.read_text(encoding="utf-8"))
            changed["extra"] = "unused-test-content"
            with self.subTest(path=path.name), replace_text(path, json.dumps(changed)), \
                    self.assertRaises(ValueError) as exc:
                replay.archives(ROOT)
            self.assertNotIn("unused-test-content", str(exc.exception))
            self.assertNotIn(str(ROOT), str(exc.exception))

    def test_duplicate_fields_nonfinite_values_and_symlinks_fail_closed(self):
        target = ROOT / "teacher-control-recovered" / "checks.json"
        text = target.read_text(encoding="utf-8")
        for invalid in ('{"verified":true,' + text[1:], text.replace("0.9401", "NaN"), "[]"):
            with replace_text(target, invalid), self.assertRaises(ValueError):
                replay.archives(ROOT)
        for link in (ROOT, target.parent, target):
            with patch.object(Path, "is_symlink", lambda path: path == link), self.assertRaises(ValueError):
                replay.archives(ROOT)

    def test_private_fields_are_refused_even_if_someone_updates_the_pin(self):
        name = "teacher-control-recovered"
        original = replay._bundle(ROOT, name)
        for field in ("session_id", "Authorization", "token", "owner", "tool_call_id", "transcript"):
            bundle = deepcopy(original)
            bundle["options"]["sources"][0][field] = "sensitive-placeholder"
            digest = sha256(replay._canonical(bundle).encode("utf-8")).hexdigest()
            with self.subTest(field=field), patch.dict(replay._DIGESTS, {name: digest}), \
                    replace_text(ROOT / name / "options.json", json.dumps(bundle["options"])), \
                    self.assertRaises(ValueError) as exc:
                replay.archives(ROOT)
            self.assertNotIn("sensitive-placeholder", str(exc.exception))

    def test_independent_checks_also_reject_inconsistent_records_after_loading(self):
        original = replay._bundle(ROOT, "conflict-protect")
        mutations = (
            lambda b: b["options"]["case"]["orders"][0].update(release=999),
            lambda b: b["B0"]["operations"][0].update(start=5),
            lambda b: b["B1"]["plan"]["operations"][0].update(machine_id="M4"),
            lambda b: b["checks"].update(selected="stable"),
            lambda b: b["checks"].update(late_risk=0.9),
            lambda b: b["checks"]["knowledge_rules"].pop(),
            lambda b: b["checks"]["B1"].update(change_count=True),
            lambda b: b["checks"]["candidates"]["urgent"].update(original_delay=0),
            lambda b: b["checks"]["pairing"].update(select_calls=2),
            lambda b: b["checks"]["pairing"].update(recovered=True),
            lambda b: b["service"].update(successful_choice_writes=True),
            lambda b: b["service"]["events"][3].update(action="choose", state="chosen"),
            lambda b: b["service"]["events"][-2].update(action="wait", state="chosen"),
            lambda b: b["service"]["events"][1].update(time=b["service"]["events"][0]["time"]),
        )
        for index, mutate in enumerate(mutations):
            item = deepcopy(original)
            mutate(item)
            with self.subTest(index=index), self.assertRaises(ValueError):
                replay._proof(item, "conflict", "protect")

    def test_conflict_runs_must_share_identical_options_even_if_individually_valid(self):
        load = replay._bundle

        def other_protocol(root, name):
            bundle = load(root, name)
            if name == "conflict-protect":
                for source in bundle["options"]["sources"]:
                    source["protocol"] = "2025-06-18"
                replay._proof(bundle, "conflict", "protect")
            return bundle

        with patch.object(replay, "_bundle", other_protocol), self.assertRaises(ValueError):
            replay.archives(ROOT)
