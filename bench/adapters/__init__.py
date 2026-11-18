"""One adapter per memory system. Same duck-typed shape for all:

  ingest(session)      session = {"id", "date", "turns": [{"role", "text"}]}; date = the session date
  tools() -> [schema]  OpenAI tool schemas the answering agent may call (the system's read API)
  call(name, args)     -> str
  context() -> str     text put straight into the answer prompt ("" for most systems)
  dump() -> json       what the system stored, for results/<ts>/state/
  before_answer(q)     called before each answer (q["date"] = today); Ken moves its clock here
"""


class Base:
    name = "base"

    def ingest(self, session):
        pass

    def before_answer(self, q):
        pass

    def tools(self):
        return []

    def call(self, name, args):
        raise KeyError(name)

    def context(self):
        return ""

    def dump(self):
        return None

    def close(self):
        pass


def tool(name, desc, **params):
    """Small helper for an OpenAI function schema with string/bool params."""
    props = {k: {"type": "boolean" if v == bool else "string", "description": d}
             for k, (v, d) in params.items()}
    req = [k for k, (v, _) in params.items() if v != bool]
    return {"type": "function", "function": {"name": name, "description": desc,
            "parameters": {"type": "object", "properties": props, "required": req}}}


def fmt(session):
    return "\n".join(f"[{session['date']}] {t['role']}: {t['text']}" for t in session["turns"])


def make(name, model, embedder, **kw):
    if name == "mem0":
        from .mem0 import Mem0 as C
    elif name in ("ken", "ken_find_only", "ken_cards_no", "ken_terra"):
        from .ken import Ken as C
        kw["find_only"] = name == "ken_find_only"
        kw["cards"] = "no" if name == "ken_cards_no" else "yes"
        kw["engine_tiers"] = name == "ken_terra"   # engine defaults (terra assistant); NOT the fair comparison
    else:
        raise ValueError(f"unknown system {name}")
    return C(model=model, embedder=embedder, **kw)


ALL = ["no_memory", "full_history", "transcript", "mem0", "graphiti", "ken", "ken_find_only", "ken_cards_no"]
EXTRA = ["ken_terra"]  # named only; not in `all`
