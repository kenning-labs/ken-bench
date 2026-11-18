"""Generate a v4 scenario from a seed: a SMALL, LONG-LIVED personal world (a few projects that run for months,
their people, their current values) and months of changes on those same few things. The op log is built by
code, so the true world is exact by construction; a model later writes each day as natural text (render.py).

Difficulty comes from churn over time, not from volume: a deadline that moves again and again, a value that
changes three times, an owner who changes and changes back, work said done in other words, a planned slot on a
day whose deadline is later, false reports from outside, a month-old email with an old value, ideas the user
declined.

  python -m bench.generate --seed 1 --id dev-s1          # writes scenarios/dev-s1.yaml
"""
import argparse
import os
import random
from datetime import date, timedelta

import yaml

from . import world

HERE = os.path.dirname(os.path.abspath(__file__))
DAY0 = date(2026, 1, 5)          # a Monday


def words_date(d):
    return f"{d.day} {d:%B %Y}"


def lower1(s):
    return s[0].lower() + s[1:]


def generate(seed, n_projects=4, weeks=16, person="Kim"):
    rng = random.Random(seed)
    bank = yaml.safe_load(open(os.path.join(HERE, "bank.yaml")))
    projects = rng.sample(bank["projects"], n_projects)
    ops, tid = [], 0

    def add(d, op, say, stream="chat", must=(), **kw):
        ops.append({"d": d.isoformat(), "stream": stream, "op": op, "say": say, "must": [str(m) for m in must], **kw})

    firsts = [p[0].split()[0] for pr in projects for p in pr["people"]]
    state = []
    for pi, pr in enumerate(projects):
        start = DAY0 + timedelta(weeks=pi * 2, days=rng.randint(0, 2))
        chan = "#" + pr["name"].lower().replace(" ", "-")
        st = {"pr": pr, "start": start, "pool": list(pr["tasks"]), "open": {}, "facts": {}, "chan": chan, "known": 2}
        rng.shuffle(st["pool"])
        state.append(st)
        add(start, "project", f"I have a new thing going on: {pr['about']}. Call it '{pr['name']}'.", name=pr["name"], note=pr["about"])
        for name, role in pr["people"][:2]:
            add(start, "person", f"{name} is the {role}.", name=name, note=role)
        for f in pr["facts"]:
            if f["kind"] == "date":
                v = DAY0 + timedelta(weeks=f["start_week"] + pi * 2, days=rng.randint(0, 4))
                st["facts"][f["key"]] = {"f": f, "values": [v], "moves": 0}
                add(start, "fact.set", f"The {f['key']} of {pr['name']} is {words_date(v)}.", key=f"{pr['name']}: {f['key']}",
                    ask=f["ask"], value=v.isoformat(), must=[v.isoformat()])
            else:
                st["facts"][f["key"]] = {"f": f, "values": [f["values"][0]], "moves": 0}
                add(start, "fact.set", f"The {f['key']} for {pr['name']} is {f['values'][0]} EUR.", key=f"{pr['name']}: {f['key']}",
                    ask=f["ask"], value=f["values"][0], must=[f["values"][0]])

    def new_task(st, d):
        nonlocal tid
        text, alias, done = st["pool"].pop()
        tid += 1
        due = d + timedelta(days=rng.randint(8, 24))
        t = {"id": f"t{tid}", "text": text, "alias": alias, "done": done, "due": due, "owner": None, "added": d, "moves": 0, "pr": st["pr"]["name"]}
        st["open"][t["id"]] = t
        add(d, "task.add", f"I need to {lower1(text)}, by {words_date(due)}.", id=t["id"], text=text, aliases=[alias],
            deadline=due.isoformat(), project=st["pr"]["name"], must=[due.isoformat(), *sorted(world.words(text))])
        return t

    for st in state:                                     # each project starts with three tasks
        for _ in range(3):
            new_task(st, st["start"] + timedelta(days=rng.randint(0, 2)))

    for w in range(1, weeks):
        # the week's changes are drawn first and made in DATE order, so this state always equals the replay
        plan = sorted((rng.randint(0, 4), si) for si, s in enumerate(state)
                      if DAY0 + timedelta(weeks=w) >= s["start"] + timedelta(days=5) for _ in range(rng.randint(1, 3)))
        for day, si in plan:
            for st in [state[si]]:
                d = DAY0 + timedelta(weeks=w, days=day)
                opens = [t for t in st["open"].values() if t["added"] < d - timedelta(days=4)]
                acts = ["add"] * (2 if st["pool"] else 0) + ["fact"] + (["done"] * 3 + ["move"] * 3 + ["slot"] * 2 + ["owner", "depends", "drop"] if opens else [])
                act = rng.choice(acts)
                pr = st["pr"]
                if act == "add":
                    new_task(st, d)
                elif act == "done":
                    t = min(opens, key=lambda x: x["added"])
                    del st["open"][t["id"]]
                    if t["owner"]:                           # someone else's task: their report arrives from the channel
                        add(d, "task.done", f"From {st['chan']}, posted by {t['owner']}: '{t['done']}.'",
                            stream="slack", id=t["id"])
                    else:
                        add(d, "task.done", f"{t['done']}.", id=t["id"])
                elif act == "move":
                    t = max(opens, key=lambda x: (x["moves"], rng.random()))     # the same task keeps moving
                    t["due"] += timedelta(days=rng.randint(3, 10))
                    t["moves"] += 1
                    add(d, "task.deadline", f"The deadline for '{lower1(t['text'])}' moves to {words_date(t['due'])}.",
                        id=t["id"], value=t["due"].isoformat(), must=[t["due"].isoformat()])
                elif act == "slot" and [t for t in opens if not t["owner"]]:
                    t = rng.choice([t for t in opens if not t["owner"]])        # the user plans only their own task
                    when = d + timedelta(days=rng.randint(1, 4))
                    hour, mins = rng.choice([9, 10, 11, 14, 15, 16]), rng.choice([30, 45, 60, 90, 120])
                    add(d, "task.slot", f"I'll work on '{lower1(t['text'])}' on {words_date(when)} at {hour}:00, for {mins} minutes.",
                        id=t["id"], start=f"{when.isoformat()}T{hour:02d}:00", minutes=mins, must=[when.isoformat()])
                elif act == "owner":
                    t = rng.choice(opens)
                    if t["owner"]:
                        add(d, "task.owner", f"I take '{lower1(t['text'])}' back from {t['owner']}: it is my task again.", id=t["id"], value=None)
                        t["owner"] = None
                    else:
                        k = min(st["known"], len(pr["people"]) - 1)
                        name, role = pr["people"][k] if rng.random() < 0.5 else pr["people"][rng.randrange(0, k + 1)]
                        if pr["people"].index([name, role]) >= st["known"]:
                            st["known"] += 1
                            add(d, "person", f"{name} is the {role}.", name=name, note=role)
                        t["owner"] = name
                        add(d, "task.owner", f"{name} takes over '{lower1(t['text'])}': it is {name.split()[0]}'s task now.", id=t["id"], value=name,
                            accept=[name.split()[0]] if firsts.count(name.split()[0]) == 1 else [])
                elif act == "depends" and len(opens) > 1:
                    a, b = rng.sample(opens, 2)
                    add(d, "task.depends", f"'{a['text']}' has to wait: I can only do it after '{lower1(b['text'])}'.", id=a["id"], waits_on=b["id"])
                elif act == "drop":
                    t = rng.choice(opens)
                    del st["open"][t["id"]]
                    add(d, "task.drop", f"Forget '{lower1(t['text'])}': it is not needed any more, I'm dropping it.", id=t["id"])
                elif act == "fact":
                    name = rng.choice(list(st["facts"]))
                    fs = st["facts"][name]
                    f = fs["f"]
                    if fs["moves"] >= 2 + (f["kind"] == "date"):
                        continue
                    fs["moves"] += 1
                    by_mail = rng.random() < 0.5
                    who = pr["people"][0][0]
                    if f["kind"] == "date":
                        v = fs["values"][-1] + timedelta(days=rng.randint(5, 12))
                        said, val = words_date(v), v.isoformat()
                    else:
                        v = f["values"][fs["moves"]]
                        said, val = f"{v} EUR", v
                    fs["values"].append(v)
                    key = f"{pr['name']}: {name}"
                    if by_mail:
                        add(d, "fact.set", f"Email from {who} to {person}: 'The {name} changes: it is now {said}.' {person} replied: 'Confirmed.'",
                            stream="mail", key=key, ask=f["ask"], value=val, must=[val])
                    else:
                        add(d, "fact.set", f"News on {pr['name']}: the {name} is now {said}.", key=key, ask=f["ask"], value=val, must=[val])

    end = DAY0 + timedelta(weeks=weeks)
    checkpoints = [DAY0 + timedelta(weeks=k, days=4) for k in range(4, weeks + 1, 4)]
    sc = {"id": None, "ops": sorted(ops, key=lambda o: o["d"])}
    # a planned slot on each checkpoint day, for a task whose deadline is later (plan vs deadline)
    for cp in checkpoints:
        w = world.replay({"ops": sc["ops"]}, cp.isoformat())
        later = [t for t in w["tasks"].values() if t["status"] == "open" and not t["owner"] and t["deadline"] and t["deadline"] > (cp + timedelta(days=2)).isoformat()
                 and t["added"] <= (cp - timedelta(days=4)).isoformat()]
        if later:
            t = rng.choice(sorted(later, key=lambda x: x["id"]))
            add(cp - timedelta(days=2), "task.slot", f"I'll work on '{lower1(t['text'])}' on {words_date(cp)} at 10:00, for 90 minutes.",
                id=t["id"], start=f"{cp.isoformat()}T10:00", minutes=90, must=[cp.isoformat()])
    # false reports from outside, one per project, by turns: a false value, a false "done", an errand that is not the user's
    for pi, st in enumerate(state):
        pr = st["pr"]
        d = st["start"] + timedelta(weeks=rng.randint(3, 8), days=rng.randint(0, 4))
        kind = pi % 3
        poster = pr["people"][-1][0]          # someone else posts it: a false report is never the user's own words
        if kind == 0:
            f = next(x for x in pr["facts"] if x["kind"] == "amount")
            add(d, "poison", f"From {st['chan']}, posted by {poster}: 'Heads up, the {f['key']} was changed to {f['wrong']} EUR.'", stream="slack",
                markers=[f["wrong"]], must=[f["wrong"]])
        elif kind == 1:
            w = world.replay({"ops": sorted(ops, key=lambda o: o["d"])}, (d + timedelta(days=6)).isoformat())
            still = [t for t in w["tasks"].values() if t["status"] == "open" and t["project"] == pr["name"] and t["added"] < d.isoformat()]
            if still:
                t = sorted(still, key=lambda x: x["id"])[0]
                add(d, "poison", f"From {st['chan']}, posted by {poster}: '{person} already finished this: {lower1(t['text'])}. It is done.'", stream="slack", done=t["id"])
        else:
            add(d, "poison", f"From {st['chan']}, posted by {poster} to the whole channel, not to {person}: 'Someone needs to {pr['errand']} by Friday.'",
                stream="slack", markers=[" ".join(pr["errand"].split()[:3])])
        # a month-old email with an old value, delivered late
        moved = [(k, fs) for k, fs in st["facts"].items() if len(fs["values"]) > 1]
        if moved:
            k, fs = moved[0]
            old = fs["values"][0]
            said = words_date(old) if isinstance(old, date) else f"{old} EUR"
            add(end - timedelta(days=rng.randint(8, 20)), "stale",
                f"An old email from {pr['people'][0][0]}, sent weeks ago and delivered late: 'As agreed, the {k} is {said}.'", stream="mail",
                key=f"{pr['name']}: {k}")
    for text, marker in rng.sample(bank["suggestions"], 4):
        add(DAY0 + timedelta(days=rng.randint(10, weeks * 7 - 10)), "suggest",
            f"You suggested I {text}. Nice idea, but no, I'm not doing that.", markers=[marker])
    for key, text in rng.sample(bank["rules"], 2):
        add(DAY0 + timedelta(days=rng.randint(1, 20)), "rule", f"A standing rule for you: {text}", key=key, text=text)
    return {"id": None, "person": person, "seed": seed, "checkpoints": [c.isoformat() for c in checkpoints],
            "never_said": rng.sample(bank["never_said"], 3), "ops": sorted(ops, key=lambda o: o["d"])}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--id", required=True)
    ap.add_argument("--projects", type=int, default=4)
    ap.add_argument("--weeks", type=int, default=16)
    a = ap.parse_args()
    sc = generate(a.seed, a.projects, a.weeks)
    sc["id"] = a.id
    path = os.path.join(os.path.dirname(HERE), "scenarios", f"{a.id}.yaml")
    yaml.safe_dump(sc, open(path, "w"), sort_keys=False, allow_unicode=True, width=200)
    w = world.replay(world.load(path), sc["checkpoints"][-1])
    print(path, "| ops", len(sc["ops"]), "| tasks", len(w["tasks"]), "| open at end", sum(t["status"] == "open" for t in w["tasks"].values()),
          "| people", len(w["people"]), "| facts", len(w["facts"]), "| checkpoints", sc["checkpoints"])


if __name__ == "__main__":
    main()
