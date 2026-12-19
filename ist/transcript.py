"""把 IST 本轮 conversation export 中成对的函数调用和工具结果映射为 Turn。

不保留模型中间草稿、平台凭据、用户标识、原始事件或其他会话。
"""
import json

from ist.gateway import Turn, require, tool_name


def _parse(text):
    def unique(items):
        obj = dict(items)
        if len(obj) != len(items):
            raise ValueError("工具记录存在重复字段")
        return obj

    if not isinstance(text, str):
        raise ValueError("无效字段")
    return json.loads(text, object_pairs_hook=unique)


def _tool_payload(row, name, params):
    text = row.get("content")
    require(isinstance(text, str) and text.startswith("工具 " + name + " 执行"), step="tool_name")
    # IST 把固定执行说明放在 JSON 前面。只处理工具消息的独立 JSON 行。
    pos = text.find("\n{")
    require(pos > 0, step="tool_result")
    data = _parse(text[pos + 1:])
    require(isinstance(data, dict) and not data.get("is_error") and not data.get("error"),
            step="tool_result")
    if name == "search_kb_machina_rules":
        require(data.get("knowledge_base") == "machina_rules" and data.get("results"),
                step="knowledge")
        return {"hits": [r.get("content", r.get("text", "")) for r in data["results"]
                         if isinstance(r, dict)]}
    if name in ("machina_plan", "machina_risk"):
        require(data.get("model_name") == name and data.get("input_data") == params,
                step="tool_input")
    else:
        require(tool_name(row) in ("lookup_inventory", "lookup_tooling")
                and data.get("is_error") is False, step="mcp")
        if "structured_content" in data:
            require(data["structured_content"] == data.get("output_data"), step="mcp_result")
    require(data.get("output_data") is not None, step="tool_result")
    return data["output_data"]


def transcript_turn(rows, ids, prompt):
    """只处理本轮开始到最终答复之间的工具 I/O，按 tool_call_id 一一配对。"""
    try:
        require(isinstance(rows, list) and all(isinstance(r, dict) for r in rows), step="export")
        indices = [i for i, r in enumerate(rows) if r.get("role") == "user" and r["message_id"] in ids]
        require(len(indices) == 1, step="message")
        user, *body = rows[indices[0]:]
        key = user["turn_id"]
        require(key and user.get("content") == prompt and user.get("status") == "final", step="turn_input")
        require(body and all(r.get("turn_id") == key and r.get("status") == "final" for r in body),
                step="turn")
        answer = body.pop()
        require(answer.get("role") == "assistant" and not answer.get("tool_calls")
                and answer.get("metadata", {}).get("is_final_iteration") is True
                and isinstance(answer.get("content"), str) and answer["content"].strip(),
                step="answer")
        calls, pending, claimed = [], {}, set()
        for row in body:
            if row["role"] == "assistant":
                require(row.get("tool_calls") and not pending, step="function")
                for action in row["tool_calls"]:
                    call_id = action["id"]
                    require(call_id and call_id not in claimed, step="duplicate_call")
                    claimed.add(call_id)
                    function = action["function"]
                    params = _parse(function["arguments"])
                    require(isinstance(params, dict), step="arguments")
                    pending[call_id] = (function["name"], params)
                continue
            require(row["role"] == "tool", step="interleaved")
            call_id = row["metadata"]["tool_call_id"]
            require(call_id in pending, step="tool_link")
            name, params = pending.pop(call_id)
            require(row["name"] == name, step="tool_identity")
            result = _tool_payload(row, name, params)
            calls.append({"tool_name": tool_name(row), "arguments": params,
                          "status": "completed", "result": result})
        require(not pending and calls, step="incomplete")
        return Turn(answer["content"].strip(), calls)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, RecursionError):
        require(False, step="export_format")
