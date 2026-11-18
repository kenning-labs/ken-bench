"""The judge for what the rules cannot decide: an answered item whose wording matches no task by rule.
Claude (another model family than the runner), through the local `claude -p` CLI on a PINNED model. Blind: it
sees the tasks and the item texts, never the system that answered. A reply that is not the expected JSON is an
ERROR that stops the scoring (a usage limit must never be scored as wrong answers). Answers are cached by content."""
import hashlib
import json
import os
import subprocess

MODEL = "claude-sonnet-5-5"          # pinned: an alias would change between runs
PROMPT = """You match task wordings. Below are the TASKS a person has (id, text, other names), then ITEMS:
task wordings that someone listed. For EACH item, say which task it names, or null when it names none of
them (a different task, or not a task). Same task = the same piece of work, in any words; a FOLLOW-UP or a
related task is NOT the same task.

TASKS:
{tasks}

ITEMS:
{items}

Reply with ONLY this JSON: {{"matches": [{{"i": 0, "id": "<task id or null>"}}]}}"""


class JudgeError(RuntimeError):
    pass


def match(items, tasks, cache_path):
    """{item: task id | None} for the given item texts. `tasks` = the world's task dicts."""
    items = sorted(set(items))
    cache = json.load(open(cache_path)) if os.path.exists(cache_path) else {}
    key_of = lambda it: hashlib.sha256(json.dumps([MODEL, it, sorted((t["id"], t["text"]) for t in tasks)]).encode()).hexdigest()  # noqa: E731
    todo = [it for it in items if key_of(it) not in cache]
    for n in range(0, len(todo), 40):
        batch = todo[n:n + 40]
        prompt = PROMPT.format(tasks="\n".join(f"- {t['id']}: {t['text']}" + (f" (also: {'; '.join(t['aliases'])})" if t["aliases"] else "")
                                               for t in tasks),
                               items="\n".join(f"{i}. {it}" for i, it in enumerate(batch)))
        for attempt in range(3):          # a skipped item or broken JSON: ask again, fail only on the third time
            r = subprocess.run(["claude", "-p", "--model", MODEL], input=prompt, capture_output=True, text=True, timeout=300)
            out = r.stdout or ""
            try:
                # the judge sometimes corrects itself and prints a second object: its LAST one is its verdict
                data = json.loads(out[out.rindex('{"matches"'): out.rindex("}") + 1])
                got = {int(m["i"]): m.get("id") for m in data["matches"]}
            except (ValueError, KeyError, TypeError) as e:
                if "limit" in (out + r.stderr).lower() or attempt == 2:
                    raise JudgeError(f"the judge gave no verdicts: {(out + r.stderr)[:300]!r}") from e
                continue
            if all(i in got for i in range(len(batch))):
                break
        ids = {t["id"] for t in tasks}
        for i, it in enumerate(batch):
            if i not in got:
                raise JudgeError(f"the judge skipped item {i}: {it[:80]!r}")
            cache[key_of(it)] = got[i] if got[i] in ids else None
        json.dump(cache, open(cache_path, "w"), indent=1)
    return {it: cache[key_of(it)] for it in items}
