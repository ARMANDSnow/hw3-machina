"""Synthetic records in the shape of the course platform's conversation export."""
import json
import unittest

from ist.gateway import LiveError
from ist.transcript import transcript_turn


def conversation():
    question = "本轮请求"
    name = "machina_plan"
    args = {"stage": "options"}
    result = {"model_name": name, "input_data": args, "output_data": {"brief": "核验摘要"}}
    call = {"id": "call-A", "function": {"name": name, "arguments": json.dumps(args)}}
    rows = [
        {"role": "user", "content": question, "message_id": "request-A"},
        {"role": "assistant", "tool_calls": [call], "content": "内部草稿"},
        {"role": "tool", "name": name, "metadata": {"tool_call_id": call["id"]},
         "content": "工具 " + name + " 执行完成\n" + json.dumps(result)},
        {"role": "assistant", "content": "核验摘要", "metadata": {"is_final_iteration": True}},
    ]
    return [dict(row, status="final", turn_id="turn-A") for row in rows]


def answer(rows):
    return transcript_turn(rows, {"request-A"}, "本轮请求")


class TranscriptTests(unittest.TestCase):
    def test_current_turn_omits_assistant_drafts_and_prior_rounds(self):
        older = dict(conversation()[0], message_id="request-B", turn_id="turn-B")
        turn = answer([older] + conversation())
        self.assertEqual(turn.text, "核验摘要")
        self.assertEqual(turn.calls, [{"tool_name": "machina_plan", "status": "completed",
                                     "arguments": {"stage": "options"}, "result": {"brief": "核验摘要"}}])
        self.assertNotIn("内部草稿", repr(turn))

    def test_reject_transcript_that_does_not_bind_result_to_the_exact_call(self):
        for issue in ("wrong_link", "old_turn", "wrong_name", "extra_input", "arguments", "duplicate",
                      "incomplete", "repeated", "no_result", "not_final", "tool_error", "changed_prompt"):
            with self.subTest(issue=issue), self.assertRaises(LiveError):
                rows = conversation()
                if issue == "wrong_link":
                    rows[2]["metadata"]["tool_call_id"] = "call-other"
                elif issue == "old_turn":
                    rows[1]["turn_id"] = "turn-B"
                elif issue == "wrong_name":
                    rows[2]["name"] = "machina_risk"
                elif issue == "extra_input":
                    rows.insert(2, dict(rows[0], message_id="new"))
                elif issue == "arguments":
                    rows[2]["content"] = rows[2]["content"].replace("options", "select")
                elif issue == "duplicate":
                    rows[1]["tool_calls"][0]["function"]["arguments"] = '{"stage":"select","stage":"options"}'
                elif issue == "incomplete":
                    rows.pop(2)
                elif issue == "repeated":
                    rows.insert(3, rows[2])
                elif issue == "no_result":
                    rows[2]["content"] = rows[2]["content"].replace("output_data", "preview")
                elif issue == "not_final":
                    rows[-1]["metadata"]["is_final_iteration"] = False
                elif issue == "tool_error":
                    rows[2]["content"] = rows[2]["content"].replace('{"model_name"', '{"error":true,"model_name"')
                else:
                    rows[0]["content"] = "另一条消息"
                answer(rows)
