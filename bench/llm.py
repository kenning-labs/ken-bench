"""Model access: DeepSeek (real runs, v4), OpenAI (the v2/v3 runs) and offline fakes (tests, --dry-run).

One small interface:
  chat(messages, tools, allow_tools) -> {"content": str, "tool_calls": [{"id", "name", "args"}], "usage": {...}}
  complete(prompt, temperature, seed, json) -> str
  embed(texts) -> [[float]]
"""
import hashlib
import json
import math
import re

import os

MODEL = "deepseek-flash"         # v4: every agent role and every system's own calls (PLAN-v4 D1)
EFFORT = os.environ.get("KENBENCH_EFFORT", "high")   # reporter + answerer (PLAN-v4 §5)
BASE_URL = "https://api.deepseek.com"
EMBED_MODEL = "BAAI/bge-base-en-v1.5"   # local (fastembed), 768 dims: the one embedder for every system that embeds (D4)
EMBED_DIMS = 768
CONTEXT_LIMIT = 400_000          # tokens; the smoke run reads the real window (PLAN-v4 step 4)


def client():
    """The model for a real run."""
    return DeepSeek()


_embedder = None


def local_embed(texts):
    """The local embedder (fastembed, no network after the first model download)."""
    global _embedder
    if _embedder is None:
        from fastembed import TextEmbedding  # guarded: real runs only
        _embedder = TextEmbedding(EMBED_MODEL)
    # small batches: one batch of hundreds of long texts took about 7 GB per process (24 Nov 2026)
    return [list(map(float, v)) for v in _embedder.embed(list(texts), batch_size=8)]


class DeepSeek:
    """deepseek-flash on chat completions. A thinking model's `reasoning_content` must go back with its
    tool calls: callers build plain chat messages, so it is kept here by tool-call id and put back."""

    def __init__(self, model=MODEL, effort=EFFORT):
        import openai  # guarded: only real runs need it
        self.client = openai.OpenAI(api_key=os.environ["DEEPSEEK_API_KEY"], base_url=BASE_URL)
        self.model, self.effort, self._thoughts = model, effort, {}

    def chat(self, messages, tools=None, allow_tools=True):
        msgs = []
        for m in messages:
            if m["role"] == "assistant" and m.get("tool_calls"):
                thought = self._thoughts.get(m["tool_calls"][0]["id"])
                m = {**m, "content": m.get("content") or "", **({"reasoning_content": thought} if thought else {})}
            msgs.append(m)
        kw = {"reasoning_effort": self.effort} if self.effort else {}
        if tools:
            kw["tools"] = tools
            if not allow_tools:
                kw["tool_choice"] = "none"
        r = self.client.chat.completions.create(model=self.model, messages=msgs, **kw)
        msg = r.choices[0].message
        calls = [{"id": c.id, "name": c.function.name, "args": _args(c.function.arguments)} for c in msg.tool_calls or []]
        thought = getattr(msg, "reasoning_content", None)
        if calls and thought:
            self._thoughts[calls[0]["id"]] = thought
        return {"content": msg.content or "", "tool_calls": calls, "usage": _usage(r)}

    def complete(self, prompt, temperature=None, seed=None, json_mode=False):
        kw = {"response_format": {"type": "json_object"}} if json_mode else {}   # no temperature or seed in thinking mode
        r = self.client.chat.completions.create(
            model=self.model, messages=[{"role": "user", "content": prompt}],
            **({"reasoning_effort": self.effort} if self.effort else {}), **kw)
        return r.choices[0].message.content

    def embed(self, texts):
        return local_embed(texts)


def est_tokens(text):
    return len(text) // 4  # ponytail: char/4 estimate, use tiktoken if the numbers matter


class OpenAI:
    def __init__(self, model=MODEL, embed_model=EMBED_MODEL):
        import openai  # guarded: only real runs need it
        self.client, self.model, self.embed_model = openai.OpenAI(), model, embed_model

    def chat(self, messages, tools=None, allow_tools=True):
        """On /v1/responses: gpt-5.6-luna rejects function tools with reasoning on /v1/chat/completions.
        Takes chat-format messages (what answer.py builds) and maps them to Responses input items."""
        items, instructions = [], None
        for m in messages:
            if m["role"] == "system":
                instructions = m["content"]
            elif m["role"] == "tool":
                items.append({"type": "function_call_output", "call_id": m["tool_call_id"], "output": m["content"]})
            elif m["role"] == "assistant" and m.get("tool_calls"):
                if m.get("content"):
                    items.append({"role": "assistant", "content": m["content"]})
                items += [{"type": "function_call", "call_id": c["id"], "name": c["function"]["name"],
                           "arguments": c["function"]["arguments"]} for c in m["tool_calls"]]
            else:
                items.append({"role": m["role"], "content": m["content"]})
        kw = {}
        if tools:
            kw["tools"] = [{"type": "function", **t["function"]} for t in tools]
            if not allow_tools:
                kw["tool_choice"] = "none"
        r = self.client.responses.create(model=self.model, instructions=instructions, input=items, **kw)
        calls = [{"id": o.call_id, "name": o.name, "args": _args(o.arguments)}
                 for o in r.output if o.type == "function_call"]
        return {"content": r.output_text or "", "tool_calls": calls, "usage": _usage(r)}

    def complete(self, prompt, temperature=None, seed=None, json_mode=False):
        kw = {}
        if temperature is not None:
            kw["temperature"] = temperature
        if seed is not None:
            kw["seed"] = seed
        if json_mode:
            kw["response_format"] = {"type": "json_object"}
        r = self.client.chat.completions.create(
            model=self.model, messages=[{"role": "user", "content": prompt}], **kw)
        return r.choices[0].message.content

    def embed(self, texts):
        r = self.client.embeddings.create(model=self.embed_model, input=texts)
        return [d.embedding for d in r.data]


def _args(raw):
    """A tool call's arguments. A model can emit broken JSON (a runaway generation): the call
    then reaches the tool with no arguments and fails there, so the error goes back to the model
    instead of killing the run."""
    try:
        v = json.loads(raw or "{}")
        return v if isinstance(v, dict) else {}
    except ValueError:
        return {"_unparsed_arguments": (raw or "")[:200]}


def _usage(r):
    u = getattr(r, "usage", None)
    return {"in": getattr(u, "input_tokens", 0) or getattr(u, "prompt_tokens", 0) or 0,
            "out": getattr(u, "output_tokens", 0) or getattr(u, "completion_tokens", 0) or 0,
            "cached": getattr(u, "prompt_cache_hit_tokens", 0) or 0}


class Fake:
    """Deterministic offline stand-in. It is not smart; it only exercises the code paths."""

    def chat(self, messages, tools=None, allow_tools=True):
        used_tool = any(m["role"] == "tool" for m in messages)
        question = next(m["content"] for m in reversed(messages) if m["role"] == "user")
        if tools and allow_tools and not used_tool:
            name = tools[0]["function"]["name"]
            return {"content": "", "tool_calls": [{"id": "c1", "name": name, "args": {"query": question}}],
                    "usage": {"in": 0, "out": 0}}
        seen = " ".join(m["content"] for m in messages if m["role"] == "tool")
        seen = seen or messages[0]["content"].partition("Full chat history:")[2].partition("\nRules:")[0]
        return {"content": json.dumps({"answer": seen[-200:].strip() or "I don't know", "evidence": ""}),
                "tool_calls": [], "usage": {"in": 0, "out": 0}}

    def complete(self, prompt, temperature=None, seed=None, json_mode=False):
        facts = re.findall(r"^FACT: (.*)$", prompt, re.M)
        if "TASK: seed_session" in prompt:
            turns = []
            for f in facts:
                turns += [{"role": "user", "text": f}, {"role": "assistant", "text": "Noted."}]
            return json.dumps({"turns": turns})
        if "TASK: filler" in prompt:
            line = "random chat about pasta, shows and the weather, nothing about plans. " * 3
            return json.dumps({"turns": [{"role": r, "text": line} for r in ("user", "assistant") * 7]})
        return json.dumps({"missing": [], "conflicts": []})

    def embed(self, texts):
        return [_hash_vec(t) for t in texts]


def _hash_vec(text, dim=256):
    v = [0.0] * dim
    for w in re.findall(r"\w+", text.lower()):
        v[int(hashlib.md5(w.encode()).hexdigest(), 16) % dim] += 1
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def parse_json(text):
    """Models wrap JSON in prose or fences, or add a second object; take the FIRST complete
    {...} object. None when there is none."""
    text = text or ""
    dec = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch == "{":
            try:
                v, _ = dec.raw_decode(text, i)
            except ValueError:
                continue
            if isinstance(v, dict):
                return v
    return None


def render(name, section=None, **kw):
    """Load prompts/<name>.md (or one '## section' of it) and fill {{slots}}."""
    import os
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "prompts", name + ".md")
    text = open(path).read()
    if section:
        text = re.split(rf"^## {section}\s*$", text, flags=re.M)[1]
        text = re.split(r"^## ", text, flags=re.M)[0].strip() + "\n"
    for k, v in kw.items():
        text = text.replace("{{" + k + "}}", str(v))
    return text
