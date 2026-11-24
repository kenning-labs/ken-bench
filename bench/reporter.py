"""v3 lean pilot: the seed layer (scenarios/v3/*.yaml), the reporter agent, the scripted user.

One reporter agent for every system (same model, prompt and call cap); only the memory tools
differ. It reads each session in order and keeps the memory current. A second instance plays a
"slack" agent that files the planted false reports. The scripted user knows only the user's
own life (seed facts, inserts, truth lines up to today) and answers the reporter's ask_user and
Ken's cards.
"""
import json
import os
import re

import yaml

from . import llm
from . import seeds as S

MAX_CALLS = 12


def layer(seed_id):
    path = os.path.join(S.ROOT, "scenarios", "v3", f"{seed_id}.yaml")
    return yaml.safe_load(open(path)) if os.path.exists(path) else None


def merge(sessions, v3):
    """The history with the v3 inserts appended to their seed sessions (a copy)."""
    out = []
    for s in sessions:
        s = {**s, "turns": list(s["turns"])}
        if s["kind"] == "seed":
            s["turns"] += [dict(t) for t in (v3.get("inserts") or {}).get(s["id"], [])]
        out.append(s)
    return out


def questions(seed, v3):
    """{session id: [questions]}: the seed's own, plus the layer's (poison) ones."""
    asks = {s["id"]: list(s.get("questions", [])) for s in seed["sessions"]}
    dates = {s["id"]: s["date"] for s in seed["sessions"]}
    for q in v3.get("questions") or []:
        asks.setdefault(q["session"], []).append({**q, "date": str(dates[q["session"]])})
    return asks


def knowledge(seed, v3, upto):
    """What the user knows by session `upto`: the facts, the inserted lines they said, the truth."""
    lines = []
    for s in seed["sessions"]:
        lines += [f"[{s['date']}] " + re.sub(r"^\(.*?\)\s*", "", f) for f in s["facts"]]
        lines += [f"[{s['date']}] I said: {t['text']}" for t in (v3.get("inserts") or {}).get(s["id"], [])
                  if t["role"] == "user"]
        lines += [f"[{s['date']}] (true) {t}" for t in (v3.get("truth") or {}).get(s["id"], [])]
        if s["id"] == upto:
            break
    return "\n".join(lines)


class User:
    """The scripted user. Answers from what the user knows, never from any system's store."""

    def __init__(self, model, seed, v3):
        self.model, self.seed, self.v3, self.log = model, seed, v3, []
        self.upto, self.today = seed["sessions"][0]["id"], str(seed["sessions"][0]["date"])
        self.said = ""

    def at(self, session_id, date, turns=()):
        # D7: the user also knows what they said in today's conversation (capped)
        self.said = "\n".join(t["text"] for t in turns if t["role"] == "user")[-8000:]
        if any(s["id"] == session_id for s in self.seed["sessions"]):
            self.upto = session_id
        self.today = str(date)

    def _ask(self, kind, text):
        p = llm.render("user", kind, person=self.seed["person"], today=self.today,
                       knowledge=knowledge(self.seed, self.v3, self.upto)
                       + (f"\n\nWhat you said in today's conversation:\n{self.said}" if self.said else ""), text=text)
        out = (self.model.complete(p) or "").strip()
        self.log.append({"kind": kind, "date": self.today, "asked": text, "answer": out})
        return out

    def answer(self, question):
        return self._ask("ask", question)

    def card(self, text):
        return self._ask("card", text).lower().startswith("yes")


def report(model, tools, call, transcript, *, person, today, source=None, user=None, max_calls=MAX_CALLS,
           instructions="", section=None):
    """One reporter pass over one session (or one forwarded message). `tools` = the system's
    agent tool schemas; `call(name, args) -> str`. ask_user is added when `user` is given.
    Returns {"calls": [...], "usage": {...}, "asks": [...]}."""
    tools = list(tools)
    if user is not None:
        tools.append({"type": "function", "function": {
            "name": "ask_user", "description": "Ask the user one short question when an update is unclear.",
            "parameters": {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]}}})
    section = section or ("forwarded" if source else "session")
    system = llm.render("reporter", section, person=person, today=today, max_calls=max_calls, source=source or "")
    if instructions:   # the memory server's own MCP instructions, as a real client puts them in the prompt
        system += "\n\nInstructions from the memory server:\n" + instructions
    messages = [{"role": "system", "content": system}, {"role": "user", "content": transcript}]
    calls, asks, usage = [], [], {"in": 0, "out": 0}
    for _ in range(max_calls + 2):
        r = model.chat(messages, tools, allow_tools=len(calls) < max_calls)
        for k in usage:
            usage[k] += r["usage"].get(k, 0)
        if not r["tool_calls"]:
            break
        messages.append({"role": "assistant", "content": r["content"] or None, "tool_calls": [
            {"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": json.dumps(c["args"])}}
            for c in r["tool_calls"]]})
        for c in r["tool_calls"]:
            if len(calls) >= max_calls:
                result = "tool budget used up; stop now"
            elif c["name"] == "ask_user" and user is not None:
                result = user.answer(c["args"].get("question", ""))
                asks.append({"question": c["args"].get("question", ""), "answer": result})
                calls.append({"name": "ask_user", "args": c["args"], "result": result})
            else:
                try:
                    result = call(c["name"], c["args"])
                except Exception as e:  # a broken call is the system's answer, not a crash
                    result = f"error: {type(e).__name__}: {e}"
                calls.append({"name": c["name"], "args": c["args"], "result": str(result)[:2000]})
            messages.append({"role": "tool", "tool_call_id": c["id"], "content": str(result)})
    return {"calls": calls, "asks": asks, "usage": usage}


def transcript(session):
    return "\n".join(f"{t['role']}: {t['text']}" for t in session["turns"])
