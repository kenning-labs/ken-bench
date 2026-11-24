"""The one answering agent. Same model, prompt and tool budget for every system;
only the memory tools differ."""
import json
import time

from . import llm

MAX_CALLS = 6


def answer(model, adapter, q, person, max_calls=MAX_CALLS, prompt="answer"):
    t0, calls, usage = time.time(), [], {"in": 0, "out": 0}
    out = {"answer": None, "evidence": "", "tool_calls": calls, "usage": usage, "error": None}
    try:
        adapter.before_answer(q)
        ctx = adapter.context()
    except OverflowError as e:
        out.update(error=str(e), seconds=round(time.time() - t0, 3))
        return out
    system = llm.render(prompt, person=person, today=q["date"], max_calls=max_calls,
                        context=("\n" + ctx + "\n") if ctx else "")
    messages = [{"role": "system", "content": system}, {"role": "user", "content": q["q"]}]
    tools = adapter.tools()
    try:
        for _ in range(max_calls + 2):  # hard stop even if a model ignores tool_choice
            r = model.chat(messages, tools or None, allow_tools=len(calls) < max_calls)
            for k in usage:
                usage[k] += r["usage"].get(k, 0)
            if not r["tool_calls"]:
                break
            messages.append({"role": "assistant", "content": r["content"] or None, "tool_calls": [
                {"id": c["id"], "type": "function",
                 "function": {"name": c["name"], "arguments": json.dumps(c["args"])}} for c in r["tool_calls"]]})
            for c in r["tool_calls"]:
                if len(calls) >= max_calls:
                    result = "tool budget used up; answer now"
                else:
                    try:
                        result = adapter.call(c["name"], c["args"])
                    except Exception as e:  # a broken tool call is the system's result, not a crash
                        result = f"error: {e}"
                    calls.append({"name": c["name"], "args": c["args"], "result": result[:4000],
                                  "result_chars": len(result)})   # read size: what the answerer had to take in
                messages.append({"role": "tool", "tool_call_id": c["id"], "content": result})
        parsed = llm.parse_json(r["content"]) or {}
        out.update(answer=parsed.get("answer", r["content"]), evidence=parsed.get("evidence", ""))
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
    out["seconds"] = round(time.time() - t0, 3)
    return out
