"""Write a v4 scenario's days as natural text. The op log says WHAT is said on each day by each writer; a model
writes HOW: a real chat between the user and their assistant, an email thread, Slack messages. Every key value
of the day (`must`: dates as ISO, amounts) has to survive in the text, or the session is written again. The
result is frozen in histories/<id>.jsonl, so every system and every run reads the same words.

  python -m bench.render --id dev-s1
"""
import argparse
import json
import os

from . import budget, llm, world

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHAT = """Write a realistic chat between {person} and their AI assistant, on {date}: 8 to 14 messages.
In this chat {person} gets the points below across, in their own casual words, the way a busy person really
writes: a point comes up in the middle of a message, with the reason or a bit of story around it; two points may
share a message; never as a list, never in quotation marks. Between the points there is ordinary talk that
carries no fact: how the day is going, a joke, a complaint about the weather, a thank-you. The assistant answers
briefly and warmly, may ask one short question that {person} answers, and NEVER states a new fact, date, amount
or task of its own.

Rules:
- Every point must come across clearly and completely, with its exact dates (write a date like "17 March 2026")
  and amounts. A reader must be able to recover each point from the chat alone.
- A task keeps its exact key words (the same verb and the same object as in the point), so it is still
  clearly the same task.
- A change of a date or an amount is told as plain news. Never say or hint that something is now out of date,
  must be updated, fixed, checked or told to someone: that would be a new to-do, and it is not in the points.
- Do NOT add any other task, date, amount, person, decision or promise. The everyday talk must not contain
  anything that could be mistaken for a task, a plan or a fact about the projects.

Points:
{points}

Reply with ONLY this JSON: {{"turns": [{{"role": "user" | "assistant", "text": "..."}}]}}"""
OTHER = """Write the text below as it would really look in {where}, on {date}: {shape}
Keep every fact of the points exactly, with exact dates (written like "17 March 2026") and amounts. Keep exactly
WHO posts or sends each message, as the points say: never make another person the author. Add realistic wording
around them (a greeting, a sign-off, a short remark), but do NOT
add any other task, date, amount, person or decision.

Points:
{points}

Reply with ONLY this JSON: {{"turns": [{{"role": "user", "text": "..."}}]}}"""
SHAPES = {"mail": ("an email inbox", "one or two short emails, each with From, To and a body."),
          "slack": ("a team Slack channel", "one to three Slack messages, each with the poster's name.")}
TRIES = 4


def missing(text, must, year):
    t = world._norm(text, year)
    return [m for m in must if world._norm(m, year) not in t.split() and world._norm(m, year) not in t]


def render(sc, model):
    year, out, redo = str(sc["ops"][0]["d"])[:4], [], 0
    by = {}
    for o in sc["ops"]:
        by.setdefault((o["d"], o.get("stream", "chat")), []).append(o)
    for s in world.sessions(sc):
        ops = by[(s["date"], s["stream"])]
        points = "\n".join(f"- {o['say']}" for o in ops)
        must = [m for o in ops for m in o.get("must") or []]
        if s["stream"] == "chat":
            prompt = CHAT.format(person=sc["person"], date=s["date"], points=points)
        else:
            where, shape = SHAPES[s["stream"]]
            prompt = OTHER.format(where=where, date=s["date"], shape=shape, points=points)
        for n in range(TRIES):
            data = llm.parse_json(model.complete(prompt, json_mode=True)) or {}
            turns = [t for t in data.get("turns") or [] if isinstance(t, dict) and t.get("text")]
            lost = missing(" ".join(t["text"] for t in turns), must, year) if turns else must or ["(no text)"]
            if turns and not lost:
                break
            redo += 1
            prompt += f"\n\nYour last text lost these values: {lost}. Write it again and keep them exactly."
        else:
            raise RuntimeError(f"{s['id']}: the text keeps losing {lost}")
        out.append({**s, "turns": [{"role": t.get("role", "user"), "text": t["text"]} for t in turns], "hints": [o["say"] for o in ops]})
        print(f"  {s['id']}: {len(turns)} turns", flush=True)
    return out, redo


def path(sid):
    return os.path.join(ROOT, "histories", f"{sid}.jsonl")


def load(sid):
    """The frozen text of a scenario, or None when it was not rendered (the plain hints are used then)."""
    p = path(sid)
    return [json.loads(line) for line in open(p)] if os.path.exists(p) else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--id", required=True)
    a = ap.parse_args()
    sc = world.load(os.path.join(ROOT, "scenarios", f"{a.id}.yaml"))
    meter = budget.install()
    meter.tag = f"v4:render:{a.id}"
    sessions, redo = render(sc, llm.DeepSeek(effort="medium"))
    os.makedirs(os.path.dirname(path(a.id)), exist_ok=True)
    with open(path(a.id), "w") as f:
        for s in sessions:
            f.write(json.dumps(s, ensure_ascii=False) + "\n")
    print(f"{path(a.id)}: {len(sessions)} sessions, {redo} rewrites, {sum(len(t['text']) for s in sessions for t in s['turns']) // 4} tokens approx, "
          f"{round(meter.spent(meter.tag), 3)} USD")


if __name__ == "__main__":
    main()
