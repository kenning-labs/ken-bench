"""v3 agent arms: the same reporter writes to each system through the tools that system ships
for agents. The answer agent then reads with the v2 read tools.

- KenAgent: Ken's own MCP tools (descriptions and schemas from the engine), called through the
  MCP server in-process. The chat reporter runs on the USER token; the slack reporter on an
  AGENT token (`mcp:agent:slack`), so every write it makes is a card. Every card a write
  returns goes to the scripted user, as a real MCP client relays it.
- Mem0Agent: the OpenMemory MCP tool set (add_memories, search_memory, list_memories,
  delete_memories) over the same mem0 OSS Memory as the raw arm. No consent step.
- StateFile: the agent keeps one markdown file (read_state, write_state) with a declared tasks
  table. No consent step.

snapshot() = the system's whole read output, for the T4/T5 graders.
"""
import json
import os

from mcp_types import TextContent  # noqa: F401 - only to fail early when ken[mcp] is missing

from . import Base, tool
from .ken import Ken
from .mem0 import GET_ALL, USER, Mem0, _results

KEN_AGENT_TOOLS = ["tasks", "find", "world", "get_context", "who_is", "events", "add_task", "complete_task",
                   "discard_task", "reschedule_task", "schedule_task", "assign_task", "link_tasks", "log_event", "remember",
                   "forget", "tell"]
MAX_DECIDE_ROUNDS = 5


class KenAgent(Ken):
    name = "ken_agent"

    def __init__(self, **kw):
        super().__init__(**kw)
        self.srv = self.ms.build_server()
        self.user, self.cardlog = None, []

    def set_today(self, date):
        self._now(date)

    def instructions(self):
        return self.srv.instructions or ""

    def agent_tools(self, source=None):
        return [{"type": "function", "function": {"name": n, "description": self._schemas[n].description,
                                                  "parameters": self._schemas[n].input_schema}}
                for n in KEN_AGENT_TOOLS]

    def _call_as(self, caller, name, args):
        tok = self.ms._CALLER.set(caller)
        try:
            r = self._run(self.srv.call_tool(name, args))
        finally:
            self.ms._CALLER.reset(tok)
        return "\n".join(c.text for c in r.content if getattr(c, "text", None))

    def agent_call(self, name, args, source=None):
        if name not in KEN_AGENT_TOOLS:
            raise KeyError(name)
        allowed = self._schemas[name].input_schema.get("properties", {})
        out = self._call_as(f"mcp:agent:{source}" if source else "mcp:user", name,
                            {k: v for k, v in args.items() if k in allowed})
        try:
            ids = (json.loads(out).get("cards") or []) if out.startswith("{") else []
        except ValueError:
            ids = []
        if ids and self.user is not None:
            self._decide(ids, source)
        self._dirty = True
        return out

    def _decide(self, ids, source):
        """Each card a write raised goes to the scripted user; a decision may raise another."""
        todo, done = list(ids), set()
        for _ in range(MAX_DECIDE_ROUNDS):
            cards = {c["card_id"]: c for c in self._run(self.ms.pending_cards())}
            batch = [i for i in dict.fromkeys(todo) if i in cards and i not in done]
            if not batch:
                return
            todo = []
            for i in batch:
                c = cards[i]
                # the card as a client shows it: title, question, "now:" the value it replaces, the note
                text = "\n".join(ln for ln in self.ms.render_card(c).splitlines() if not ln.strip().startswith("id "))
                # v4: an oracle user answers from the card itself (and may drop single statements)
                yes, edited = self.user.card_obj(c, text) if hasattr(self.user, "card_obj") else (self.user.card(text), "")
                r = json.loads(self._call_as("mcp:user", "decide", {"card_id": i, "approved": yes,
                                                                    **({"edited": edited} if edited else {})}))
                done.add(i)
                todo += r.get("cards") or []
                self.cardlog.append({"date": os.environ.get("KEN_NOW"), "from": source or "chat", "card": text,
                                     "approved": yes, "outcome": r.get("outcome")})

    def relay_pending(self):
        """Cards Ken raised on its own (a "done?" on an overdue task, a "still real?"): a client
        relays pending() to the user, so the scripted user answers them after each session."""
        if self.user is not None:
            self._decide([c["card_id"] for c in self._run(self.ms.pending_cards())], "ken")

    def tools(self):
        return super().tools() + [{"type": "function", "function": {
            "name": "events", "description": self._schemas["events"].description,
            "parameters": self._schemas["events"].input_schema}}]

    def call(self, name, args):
        if name == "events":
            return self._call_as("mcp:user", "events", args)
        return super().call(name, args)

    def snapshot(self):
        return json.dumps({"world": json.loads(self._run(self.ms.world())),
                           "tasks_all": json.loads(self._run(self.ms.tasks(status="all"))),
                           "events": json.loads(self._run(self.ms.events(since="2020-01-01")))},
                          ensure_ascii=False)

    def dump(self):
        return {**super().dump(), "cardlog": self.cardlog}


def _fn(name, desc, props, req):
    return {"type": "function", "function": {"name": name, "description": desc,
                                             "parameters": {"type": "object", "properties": props, "required": req}}}


class Mem0Agent(Mem0):
    name = "mem0_agent"

    def instructions(self):
        return ""

    def set_today(self, date):
        self._date = str(date)

    def agent_tools(self, source=None):
        # the OpenMemory MCP server's tool set and wording (mem0's own MCP for agents)
        return [
            _fn("add_memories", "Add a new memory. This method is called everytime the user informs anything about "
                "themselves, their preferences, or anything that has any relevant information which can be useful "
                "in the future conversation. This can also be called when the user asks you to remember something.",
                {"text": {"type": "string"}}, ["text"]),
            _fn("search_memory", "Search through stored memories. This method is called EVERYTIME the user asks "
                "anything.", {"query": {"type": "string"}}, ["query"]),
            _fn("list_memories", "List all memories in the user's memory", {}, []),
            _fn("delete_memories", "Delete specific memories by their IDs",
                {"memory_ids": {"type": "array", "items": {"type": "string"}}}, ["memory_ids"]),
        ]

    def agent_call(self, name, args, source=None):
        if name == "add_memories":
            r = self.m.add([{"role": "system", "content": f"Today is {self._date}."},
                            {"role": "user", "content": str(args.get("text", ""))}], user_id=USER,
                           metadata={"session_date": self._date, "source": source or "chat"})
            return json.dumps([{"id": x.get("id"), "memory": x.get("memory"), "event": x.get("event")}
                               for x in _results(r)], ensure_ascii=False)
        if name == "search_memory":
            res = self.m.search(str(args.get("query", "")), filters={"user_id": USER}, top_k=10)
            return json.dumps([{"id": x.get("id"), "memory": x.get("memory")} for x in _results(res)], ensure_ascii=False)
        if name == "list_memories":
            return json.dumps([{"id": x.get("id"), "memory": x.get("memory")} for x in self._all()], ensure_ascii=False)
        if name == "delete_memories":
            ids = args.get("memory_ids") or []
            for i in ids:
                self.m.delete(i)
            return f"deleted {len(ids)}"
        raise KeyError(name)

    def _all(self):
        return _results(self.m.get_all(filters={"user_id": USER}, top_k=GET_ALL))

    def snapshot(self):
        return "\n".join(f"- {x.get('memory')} (session {(x.get('metadata') or {}).get('session_date', '?')})"
                         for x in self._all())


STATE_FORMAT = """Rewrite the user's whole state file (it replaces the old one). Keep this format:

## Tasks
| task | deadline | owner | project | status | depends on |
|---|---|---|---|---|---|
(status: open, done or dropped; deadline as YYYY-MM-DD or empty; owner empty = the user)

## Events
- YYYY-MM-DD: what happened

## People
- name: who they are, what they own

## Projects
- name: what it is, its key dates and facts

## Documents
- name: what it is, which project

## Facts
- the current value of things (prices, amounts, dates)

## Preferences
- how the user likes things"""


class StateFile(Base):
    name = "state_file"

    def instructions(self):
        return ""

    def __init__(self, **_):
        self.text = ""

    def set_today(self, date):
        pass

    def agent_tools(self, source=None):
        return [tool("read_state", "Read the user's whole state file (markdown)."),
                _fn("write_state", STATE_FORMAT, {"content": {"type": "string"}}, ["content"])]

    def agent_call(self, name, args, source=None):
        if name == "read_state":
            return self.text or "(empty file)"
        if name == "write_state":
            self.text = str(args.get("content", ""))
            return f"saved ({len(self.text)} chars)"
        raise KeyError(name)

    def tools(self):
        return [tool("read_state", "Read the user's whole state file (markdown).")]

    def call(self, name, args):
        if name == "read_state":
            return self.text or "(empty file)"
        raise KeyError(name)

    def snapshot(self):
        return self.text

    def dump(self):
        return {"state_md": self.text}


def make(name, model, embedder):
    from .baselines import FullHistory, Search
    cls = {"ken_agent": KenAgent, "mem0_agent": Mem0Agent, "state_file": StateFile, "full_history": FullHistory, "search": Search}[name]
    return cls(model=model, embedder=embedder)
