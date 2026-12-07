"""Ken (Kenning Labs), the engine from the local checkout (`pip install -e ../ken/engine[mcp]`).

How it runs: IN-PROCESS. One fresh Ken per scenario run: a temp KEN_HOME with its own
ken.db and config.yaml (`llm: {provider: openai, api_key: <OPENAI_API_KEY>, tiers: {fast, reasoning: llm.MODEL}}`, deleted at close; `ken_terra` keeps the engine
default models, OpenAI Decisions on by default). The engine loop (`app.tick_guarded`) is an
asyncio task on this adapter's own event loop, in the harness's Python process, so
`os.environ["KEN_NOW"]` (read by the engine on every clock call) moves per session with no
restart. The MCP tools are called directly as Python functions from `ken.mcp_server`
(tell, tasks, world, who_is, find, get_context, pending_cards, decide): no subprocess, no HTTP.
The loop only advances while one of those calls runs (`loop.run_until_complete`).

Ingest, per session in order:
- KEN_NOW = the session date at 12:00 local; `at` = the same value.
- The session's USER turns only (the facts are the user's words; assistant turns are noise
  and would eat the length cap), each prefixed "User:", packed in order into as few
  `tell(text, source="chat", at=...)` calls as fit Ken's 2,000-char tell cap
  (`mcp_server._MAX_TEXT`). A short session = one tell; a long one = a few, never cut mid-text.
- After each tell, a scripted user answers ONLY the cards that tell raised (the card ids the
  tell returns, i.e. the cards stamped with its action id) and the cards those decisions raise
  (restaled / reasked): decide(card_id, True), or False for `ken_cards_no`. Every other card
  (the maintainer's "still real?" / "done?", any system card) is left open, as a real user
  often ignores them; per session we record how many were open after ingest, with titles.
  `raised_by` is not used to tell them apart: the reconciler raises both kinds.
- Engine model usage during ingest (tokens per model) is counted by `Usage` (see there).

Read tools for the answering agent: tasks, world, who_is, find, get_context, with the
engine's own MCP descriptions and schemas; `find_only=True` (`ken_find_only`) exposes only
`find`. KEN_NOW = the question date (12:00) before each answer.

dump(): the engine commit and effective models, per-session cards and tell outcomes, and a
checkpoint (world() + tasks() JSON) taken before the first answer after each ingest, plus a final one.

Offline (tests, --dry-run, `model` is llm.Fake): no key, so the engine runs with
`FakeKenLLM`, a deterministic stand-in for the reconciler model, the way the engine's own tests do
(Engine() + Assistant(llm=fake), no judge, no Decisions).
"""
import asyncio
import json
import os
import re
import shutil
import subprocess
import tempfile
from collections import Counter

from .. import llm
from . import Base

ENGINE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                          "..", "ken")
READ_TOOLS = ["tasks", "world", "who_is", "find", "get_context"]
SETTLE = 0.3          # seconds
TELL_TIMEOUT = 240.0   # seconds; a reasoning-tier turn on a long report can be slow
MAX_DECIDE_ROUNDS = 5  # a decision may raise a fresh card; stop after this many rounds


def engine_commit():
    try:
        return subprocess.run(["git", "-C", ENGINE_DIR, "rev-parse", "HEAD"], capture_output=True,
                              text=True).stdout.strip() or None
    except OSError:
        return None


def pack(session, cap):
    """The session's user turns, 'User: ...', in order, in as few texts of <= cap chars as fit."""
    out, cur = [], ""
    for t in session["turns"]:
        if t["role"] != "user":
            continue
        line = "User: " + " ".join(t["text"].split())
        while len(line) > cap:                    # one over-long turn: split it, never truncate
            if cur:
                out.append(cur)
                cur = ""
            out.append(line[:cap])
            line = line[cap:]
        if cur and len(cur) + 1 + len(line) > cap:
            out.append(cur)
            cur = ""
        cur = f"{cur} {line}" if cur else line
    return out + ([cur] if cur else [])


class Usage:
    """Counts the engine's model usage with no engine change: while installed, every
    httpx.AsyncClient.send and httpx2.AsyncClient.send is wrapped (the openai SDK uses httpx2).
    The global spend guard (bench/budget.py) sits under this wrapper and sees the same calls. Both engine clients go through it: the openai SDK
    (the reconciler on the reasoning tier, the LLM judge on the fast tier) and Decisions (raw httpx
    POST /v1/decisions). Per call: the model from the request JSON, tokens from the response
    JSON `usage` (input_tokens/output_tokens, or prompt_tokens/completion_tokens). A call
    with no `usage` field is still counted in `calls` and in `no_usage`."""

    def __init__(self):
        self.by_model = {}

    def install(self):
        import importlib
        self._orig = {}
        for name in ("httpx", "httpx2"):           # the openai SDK >= 3 sends through httpx2
            try:
                mod = importlib.import_module(name)
            except ImportError:
                continue
            self._orig[mod] = mod.AsyncClient.send
            mod.AsyncClient.send = self._wrap(mod.AsyncClient.send)
        return self

    def _wrap(self, orig):
        me = self

        async def send(client, request, **kw):
            resp = await orig(client, request, **kw)
            try:
                if "json" in resp.headers.get("content-type", ""):
                    await resp.aread()                 # cached on the response; the caller reads it again
                    me.add(json.loads(request.content or b"{}"), resp.json())
            except Exception:  # noqa: BLE001 - counting must never break the engine
                pass
            return resp
        return send

    def uninstall(self):
        for mod, orig in self._orig.items():
            mod.AsyncClient.send = orig

    def add(self, req, data):
        if not isinstance(req, dict) or not req.get("model"):
            return
        u = (data.get("usage") if isinstance(data, dict) else None) or {}
        m = self.by_model.setdefault(req["model"], {"calls": 0, "in": 0, "out": 0, "no_usage": 0})
        m["calls"] += 1
        m["in"] += int(u.get("input_tokens", u.get("prompt_tokens", 0)) or 0)
        m["out"] += int(u.get("output_tokens", u.get("completion_tokens", 0)) or 0)
        m["no_usage"] += not u

    def snapshot(self):
        return {k: dict(v) for k, v in self.by_model.items()}

    @staticmethod
    def total(parts):
        out = {}
        for p in parts:
            for m, u in p.items():
                t = out.setdefault(m, {k: 0 for k in u})
                for k, v in u.items():
                    t[k] += v
        return out

    @staticmethod
    def minus(a, b):
        out = {m: {k: v - b.get(m, {}).get(k, 0) for k, v in u.items()} for m, u in a.items()}
        return {m: u for m, u in out.items() if u["calls"]}


class FakeKenLLM:
    """Offline stand-in for the reconciler: from each told text it adds one task (the first 60
    chars) and remembers one person (the first capitalized word after 'User:'), which raises a
    card. Not smart; it only exercises the engine paths."""

    async def complete(self, system, messages, *, tools=None):
        specs = {t.name: t for t in tools or []}
        last = messages[-1]["content"] if messages else ""
        text = last if isinstance(last, str) else json.dumps(last)
        body = text.split("User:", 1)[-1].strip()
        if "add_task" in specs and body:
            await specs["add_task"].fn(text=body[:60])
        name = re.search(r"\b([A-Z][a-z]{2,})\b", body)
        if "remember_person" in specs and name:
            await specs["remember_person"].fn(name=name.group(1), note=f"{name.group(1)} came up in chat")
        return "noted"


class Ken(Base):
    name = "ken"

    def __init__(self, model=None, find_only=False, cards="yes", engine_tiers=False, **_):
        from ken import app, config, db, mcp_server   # guarded: pip install -e ../ken/engine[mcp]
        from ken.llm import resolve_model
        self.ms, self.find_only, self.approve = mcp_server, find_only, cards != "no"
        self.fake = isinstance(model, llm.Fake)
        # v4: Ken as Ken Cloud ships it. Its model = the bench model (DeepSeek, both tiers, max effort);
        # Decisions on its own OpenAI key when one is set (PLAN-v4 D2: used, costed, disclosed).
        llm_cfg = {"api_key": "" if self.fake else os.environ.get("DEEPSEEK_API_KEY", ""), "base_url": llm.BASE_URL,
                   "api_style": "chat", "reasoning_effort": "max"}
        if not self.fake and not llm_cfg["api_key"]:
            raise RuntimeError("ken: DEEPSEEK_API_KEY is not set")
        if self.fake:
            dec_cfg = {"enabled": False}
        elif os.environ.get("TYPESAFE_API_KEY"):       # the typed judge + ranker on Jev (decisions.provider: jev)
            dec_cfg = {"provider": "jev", "api_key": os.environ["TYPESAFE_API_KEY"]}
        elif os.environ.get("OPENAI_API_KEY"):         # or on OpenAI Decisions
            dec_cfg = {"api_key": os.environ["OPENAI_API_KEY"]}
        else:
            dec_cfg = {"enabled": False}
        if not engine_tiers:
            llm_cfg["tiers"] = {"fast": llm.MODEL, "reasoning": llm.MODEL}
        self.loop = asyncio.new_event_loop()
        self._schemas = {t.name: t for t in self._run(mcp_server.build_server().list_tools())}
        self._env = {k: os.environ.get(k) for k in ("KEN_HOME", "KEN_NOW")}
        self.home = tempfile.mkdtemp(prefix="kenbench-ken-")
        os.environ["KEN_HOME"] = self.home
        db.configure()
        config.write_private(config.config_path(), json.dumps({"llm": llm_cfg, "decisions": dec_cfg}))   # JSON is YAML
        self._run(db.init_db())
        self.usage = Usage().install()
        if self.fake:
            from ken.agents.assistant import Assistant
            from ken.engine import Engine
            eng = Engine()
            eng.register_agent(Assistant(llm=FakeKenLLM()), assistant=True)
            models = {"assistant": "fake", "judge": None, "decisions": None}
        else:
            from ken.decisions import build_decisions
            eng = app.build_engine()
            models = {"assistant": resolve_model(llm_cfg, tier="reasoning", agent="Assistant"),
                      "judge": resolve_model(llm_cfg, tier="fast", agent="Judge"),
                      "decisions": getattr(build_decisions(dec_cfg, llm_cfg), "model", None),
                      "judge_class": type(eng.judge).__name__}
        self.engine_task = self.loop.create_task(self._tick_forever(app, eng))
        self.meta = {"engine_commit": engine_commit(), "models": models, "tiers": llm_cfg.get("tiers", "engine default"), "cards": "approve" if self.approve else "reject",
                     "find_only": find_only, "tell_cap_chars": mcp_server._MAX_TEXT, "sessions": []}
        self.checkpoints, self._dirty, self._last = [], False, None

    @staticmethod
    async def _tick_forever(app, eng):
        while True:
            await app.tick_guarded(eng)
            await asyncio.sleep(0.05)

    def _run(self, coro):
        return self.loop.run_until_complete(coro)

    @staticmethod
    def _now(date):
        os.environ["KEN_NOW"] = f"{date}T12:00"
        return os.environ["KEN_NOW"]

    def ingest(self, session):
        at = self._now(session["date"])
        before = self.usage.snapshot()
        rec = {"id": session["id"], "date": session["date"], "tells": 0, "outcomes": Counter(), "cards": []}
        for text in pack(session, self.ms._MAX_TEXT):
            out = json.loads(self._run(self.ms.tell(text, "chat", timeout=TELL_TIMEOUT, at=at)))
            rec["tells"] += 1
            rec["outcomes"][out.get("outcome") or ("reply" if out.get("text") else "none")] += 1
            rec["cards"] += self._decide(out.get("cards") or [])
        self._run(asyncio.sleep(SETTLE))              # let the tick that served the last tell finish
        rec["cards_raised"] = len(rec["cards"])
        left = self._run(self.ms.pending_cards())     # not ours: maintainer / system cards, left unanswered
        rec["left_open"] = len(left)
        rec["left_open_titles"] = [f"{c['title']}: {c['question']}" for c in left]
        rec["outcomes"] = dict(rec["outcomes"])
        rec["usage"] = Usage.minus(self.usage.snapshot(), before)
        self.meta["sessions"].append(rec)
        self._dirty, self._last = True, session["id"]

    def _decide(self, ids):
        """Answer only the cards this ingest raised: the ids a tell returns (gate.cards_for its
        action id), then the ids each decision returns (a restaled / reasked card)."""
        seen, todo, done = [], list(ids), set()
        for _ in range(MAX_DECIDE_ROUNDS):
            open_cards = {c["card_id"]: c for c in self._run(self.ms.pending_cards())}
            batch = [i for i in dict.fromkeys(todo) if i in open_cards and i not in done]
            if not batch:
                break
            todo = []
            for i in batch:
                c = open_cards[i]
                r = json.loads(self._run(self.ms.decide(i, self.approve)))
                done.add(i)
                todo += r.get("cards") or []
                seen.append({"title": c["title"], "question": c["question"], "raised_by": c["raised_by"],
                             "outcome": r.get("outcome")})
        return seen

    def _checkpoint(self, label):
        self.checkpoints.append({"after_session": label, "ken_now": os.environ.get("KEN_NOW"),
                                 "world": json.loads(self._run(self.ms.world())),
                                 "tasks": json.loads(self._run(self.ms.tasks()))})

    def before_answer(self, q):
        if self._dirty:
            self._checkpoint(self._last)
            self._dirty = False
        self._now(q["date"])

    def tools(self):
        names = ["find"] if self.find_only else READ_TOOLS
        return [{"type": "function", "function": {"name": n, "description": self._schemas[n].description,
                                                  "parameters": self._schemas[n].input_schema}} for n in names]

    def call(self, name, args):
        if name not in (["find"] if self.find_only else READ_TOOLS):
            raise KeyError(name)
        allowed = self._schemas[name].input_schema.get("properties", {})
        return self._run(getattr(self.ms, name)(**{k: v for k, v in args.items() if k in allowed}))

    def dump(self):
        if self._dirty or not self.checkpoints:
            self._checkpoint(self._last)
            self._dirty = False
        sessions = self.meta["sessions"]
        return {**self.meta, "cards_total": sum(s["cards_raised"] for s in sessions),
                "ingest_usage": Usage.total([s["usage"] for s in sessions]),
                "engine_usage_total": self.usage.snapshot(),   # also any scheduled work outside ingest
                "tells_total": sum(s["tells"] for s in sessions), "checkpoints": self.checkpoints}

    def close(self):
        self.usage.uninstall()
        self.engine_task.cancel()
        try:
            self._run(self.engine_task)
        except (asyncio.CancelledError, Exception):
            pass
        self.loop.close()
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.home, ignore_errors=True)
