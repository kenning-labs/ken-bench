"""Global spend guard for real runs.

`install()` wraps Client.send and AsyncClient.send of httpx and httpx2 once per process, so every OpenAI
call is counted, whoever makes it: the harness (answerer, generator, validator), the Ken engine,
mem0 and Graphiti (all use the openai SDK or raw httpx). Cost = response `usage` x PRICES.
An unpriced model is charged at the highest price (never 0), so the guard errs high.

The running total lives in a ledger file (`.spend.json`, gitignored) so the cap holds across
processes (generate.py, then run.py). Spend is kept per tag (phase:system).

- `check()`: the harness calls it before new work; raises BudgetStop at cap - RESERVE.
- the wrapper refuses any new OpenAI request at the cap itself (hard stop).
"""
import fcntl
import json
import os
import threading
import time

CACHED = {  # model -> USD per 1M cache-hit input tokens (the rest of the input pays the full price)
    "deepseek-flash": 0.006,
    "gpt-6-luna": 0.01,
}
PRICES = {  # model -> (USD per 1M input, per 1M output). developers.openai.com/api/docs/pricing, 2026-10-23
    # DeepSeek V4.1 Flash, PEAK list price (off-peak is half): the guard errs high. Secondary sources,
    # 2026-11: confirm on api-docs.deepseek.com/quick_start/pricing before a full run.
    "deepseek-flash": (0.30, 1.20),
    "gpt-5.6-luna": (0.20, 1.20),            # answering, generation, Ken's fast tier
    "gpt-5.6-terra": (2.00, 12.00),          # Ken's default reasoning tier (ken_terra only)
    "gpt-6-luna": (0.10, 0.50),              # OpenAI Decisions
    "jev-latest": (0.042, 0.0),              # TypeSafe Jev: input only
    "text-embedding-3-small": (0.02, 0.0),   # embeddings: input only
}
WORST = max(PRICES.values())
CAP = float(os.environ.get("KENBENCH_CAP_USD", "8.00"))
RESERVE = 0.25          # stop starting new work this far below the cap; the in-flight unit finishes
LEDGER = os.environ.get("KENBENCH_LEDGER") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".spend.json")


class BudgetStop(Exception):
    pass


def price(model, tin, tout, cached=0):
    pi, po = PRICES.get(model, WORST)
    cached = min(cached, tin) if model in CACHED else 0
    return pi * (tin - cached) / 1e6 + CACHED.get(model, 0) * cached / 1e6 + po * tout / 1e6


class Meter:
    def __init__(self, ledger=LEDGER, cap=CAP):
        self.ledger, self.cap, self.lock, self.tag = ledger, cap, threading.Lock(), "untagged"
        self.data = {"total_usd": 0.0, "by_tag": {}}
        if ledger and os.path.exists(ledger):
            self.data = json.load(open(ledger))

    @property
    def total(self):
        if self.ledger and os.path.exists(self.ledger):   # other processes may have spent too
            try:
                self.data = json.load(open(self.ledger))
            except ValueError:   # mid-write by another process; use the last view
                pass
        return self.data["total_usd"]

    def add(self, req, resp):
        model = req.get("model") if isinstance(req, dict) else None
        if not model:
            return
        u = (resp.get("usage") if isinstance(resp, dict) else None) or {}
        tin = int(u.get("input_tokens", u.get("prompt_tokens", 0)) or 0)
        tout = int(u.get("output_tokens", u.get("completion_tokens", 0)) or 0)
        cached = int(u.get("prompt_cache_hit_tokens") or (u.get("input_tokens_details") or {}).get("cached_tokens")
                     or (u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
        u = {**u, "_cached": cached}
        usd = price(model, tin, tout, cached)
        with self.lock:
            if not self.ledger:
                return self._apply(self.data, model, tin, tout, usd, u)
            # several processes may share the ledger: re-read under a file lock, add, write back
            with open(self.ledger, "a+") as f:
                fcntl.flock(f, fcntl.LOCK_EX)
                f.seek(0)
                raw = f.read()
                self.data = json.loads(raw) if raw.strip() else {"total_usd": 0.0, "by_tag": {}}
                self._apply(self.data, model, tin, tout, usd, u)
                f.seek(0)
                f.truncate()
                json.dump(self.data, f, indent=1)

    def _apply(self, data, model, tin, tout, usd, u):
        t = data["by_tag"].setdefault(self.tag, {"usd": 0.0, "models": {}})
        m = t["models"].setdefault(model, {"calls": 0, "in": 0, "out": 0, "no_usage": 0})
        m["calls"] += 1
        m["in"] += tin
        m["out"] += tout
        m["cached"] = m.get("cached", 0) + u.get("_cached", 0)
        m["usd"] = m.get("usd", 0.0) + usd
        m["no_usage"] += not [k for k in u if k != "_cached"]
        t["usd"] += usd
        data["total_usd"] += usd

    def _locked(self, fn):
        with self.lock, open(self.ledger, "a+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            f.seek(0)
            raw = f.read()
            self.data = json.loads(raw) if raw.strip() else {"total_usd": 0.0, "by_tag": {}}
            out = fn(self.data)
            f.seek(0)
            f.truncate()
            json.dump(self.data, f, indent=1)
            return out

    def reserve(self, usd, wait=30.0):
        """Before a unit of work: book its estimated cost. If spent + booked (by all processes) +
        this would pass cap - RESERVE, wait while other units are still booked (their real cost is
        often below the estimate), and raise BudgetStop only when nothing else is booked. A unit
        is then skipped whole, not cut halfway. Release with release(usd) when the unit ends."""
        def go(d):
            booked = d.get("reserved_usd", 0.0)
            if d["total_usd"] + booked + usd <= self.cap - RESERVE:
                d["reserved_usd"] = booked + usd
                return None
            return booked
        while True:
            booked = self._locked(go)
            if booked is None:
                return
            if booked <= 1e-9:
                raise BudgetStop(f"budget skip: spent {self.total:.4f} + estimate {usd:.4f} USD "
                                 f"> {self.cap - RESERVE:.2f}")
            time.sleep(wait)

    def release(self, usd):
        self._locked(lambda d: d.__setitem__("reserved_usd", max(0.0, d.get("reserved_usd", 0.0) - usd)))

    def check(self):
        if self.total >= self.cap - RESERVE:
            raise BudgetStop(f"budget stop: spent {self.total:.4f} USD of {self.cap:.2f}")

    def spent(self, prefix=""):
        return sum(v["usd"] for k, v in self.data["by_tag"].items() if k.startswith(prefix))


METER = None


def _is_openai(request):
    """A paid model host (the name is from v2): OpenAI (Decisions, the embedder check) or DeepSeek."""
    return request.url.host.endswith(("openai.com", "deepseek.com", "typesafe.ai"))


def _patch(mod, me):
    sync_send, async_send = mod.Client.send, mod.AsyncClient.send

    def _req(request):
        try:
            return json.loads(request.content or b"{}")
        except Exception:  # noqa: BLE001 - multipart / non-JSON bodies are not model calls
            return {}

    def send(client, request, **kw):
        if not _is_openai(request):
            return sync_send(client, request, **kw)
        if me.total >= me.cap:
            raise BudgetStop(f"hard cap: {me.total:.4f} USD")
        resp = sync_send(client, request, **kw)
        try:
            if "json" in resp.headers.get("content-type", ""):
                resp.read()
                me.add(_req(request), resp.json())
        except Exception:  # noqa: BLE001 - counting must never break the caller
            pass
        return resp

    async def asend(client, request, **kw):
        if not _is_openai(request):
            return await async_send(client, request, **kw)
        if me.total >= me.cap:
            raise BudgetStop(f"hard cap: {me.total:.4f} USD")
        resp = await async_send(client, request, **kw)
        try:
            if "json" in resp.headers.get("content-type", ""):
                await resp.aread()
                me.add(_req(request), resp.json())
        except Exception:  # noqa: BLE001
            pass
        return resp

    mod.Client.send, mod.AsyncClient.send = send, asend


def install(ledger=LEDGER, cap=CAP):
    """Idempotent. Returns the process meter. Patches httpx (raw callers: Ken's Decisions client)
    and httpx2 (the openai SDK >= 3 sends through httpx2)."""
    global METER
    if METER:
        return METER
    import importlib
    METER = Meter(ledger, cap)
    for name in ("httpx", "httpx2"):
        try:
            _patch(importlib.import_module(name), METER)
        except ImportError:
            pass
    return METER


if __name__ == "__main__":  # self-check, offline
    m = Meter(ledger=None, cap=1.0)
    m.add({"model": "gpt-5.6-luna"}, {"usage": {"prompt_tokens": 1_000_000, "completion_tokens": 100_000}})
    assert abs(m.total - 0.32) < 1e-9, m.total
    m.add({"model": "mystery"}, {"usage": {"input_tokens": 1_000_000}})
    assert abs(m.total - 2.32) < 1e-9          # unpriced -> worst price
    # DeepSeek: 1M input, 900k of it cache hits, 100k output = 0.03 + 0.0054 + 0.12
    assert abs(price("deepseek-flash", 1_000_000, 100_000, 900_000) - 0.1554) < 1e-9
    try:
        m.check()
        raise AssertionError("no stop")
    except BudgetStop:
        pass
    print("ok")
