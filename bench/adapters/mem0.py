"""mem0 open source (`pip install mem0ai`), written against its documented `Memory` API.

Fed: each session as add(messages, user_id, metadata={session_date, session_id}); the session
date is also given as a first system message and as the extraction prompt's current_date
(mem0 OSS has no reference-time argument; see __init__).
Read: its full read API, search(query) and get_all() (mem0 2.x: filters={user_id}, top_k).
Same extraction model and embedder as every other system.
"""
import os
import shutil
import tempfile

from .. import llm
from . import Base, tool

USER = "bench-user"
GET_ALL = 1000  # mem0 2.x get_all defaults to top_k=20; "list every memory" means all


class Mem0(Base):
    name = "mem0"

    def __init__(self, model=None, embedder=None, **_):
        os.environ.setdefault("MEM0_TELEMETRY", "False")
        from mem0 import Memory  # guarded: not installed by default
        import mem0.memory.main as mm
        # mem0 OSS builds its extraction prompt with current_date=None -> the wall clock (today, in
        # 2026-10), so every memory was dated wrong. Its prompt builder takes current_date; we pass
        # the session date, the same "system gets the session date" rule as Ken and Graphiti.
        self._mm, self._orig, self._date = mm, mm.generate_additive_extraction_prompt, None
        mm.generate_additive_extraction_prompt = lambda *a, **k: self._orig(*a, **{"current_date": self._date, **k})
        self.dir = tempfile.mkdtemp(prefix="kenbench-mem0-")
        self.m = Memory.from_config({
            # v4: mem0's own DeepSeek provider on the bench model; the shared local embedder (fastembed)
            "llm": {"provider": "deepseek", "config": {"model": llm.MODEL, "api_key": os.environ.get("DEEPSEEK_API_KEY")}},
            "embedder": {"provider": "fastembed", "config": {"model": llm.EMBED_MODEL, "embedding_dims": llm.EMBED_DIMS}},
            "vector_store": {"provider": "qdrant", "config": {
                "collection_name": "kenbench", "path": os.path.join(self.dir, "qdrant"),
                "embedding_model_dims": llm.EMBED_DIMS, "on_disk": True}},
            "history_db_path": os.path.join(self.dir, "history.db"),
        })

    def ingest(self, session):
        self._date = session["date"]
        msgs = [{"role": "system", "content": f"This conversation happened on {session['date']}."}]
        msgs += [{"role": t["role"], "content": t["text"]} for t in session["turns"]]
        self.m.add(msgs, user_id=USER, metadata={"session_date": session["date"], "session_id": session["id"]})

    def tools(self):
        return [tool("search", "Search the user's memories. Returns the most relevant ones.",
                     query=(str, "what to look for")),
                tool("get_all", "List every memory stored about the user.")]

    def call(self, name, args):
        if name == "search":
            res = self.m.search(args.get("query", ""), filters={"user_id": USER}, top_k=10)
        elif name == "get_all":
            res = self.m.get_all(filters={"user_id": USER}, top_k=GET_ALL)
        else:
            raise KeyError(name)
        return "\n".join(_line(r) for r in _results(res)) or "(no memories)"

    def dump(self):
        return _results(self.m.get_all(filters={"user_id": USER}, top_k=GET_ALL))

    def close(self):
        self._mm.generate_additive_extraction_prompt = self._orig
        shutil.rmtree(self.dir, ignore_errors=True)


def _results(res):
    return res.get("results", []) if isinstance(res, dict) else list(res or [])


def _line(r):
    meta = r.get("metadata") or {}
    # created_at/updated_at are the bench's wall clock, not the story's dates: not shown
    return f"- {r.get('memory')} (session {meta.get('session_date', '?')})"
