"""ken-bench runner: one scenario (an op log) played into one system by the shared reporter agent; at each
checkpoint the shared answerer answers the questions built from the true world; rules score them; the card
oracle answers consent cards. See bench/world.py.

  python run.py --scenario preview-1 --systems ken_agent,state_file --runs 3 --filler 40 --out results/mine
  python run.py --dry-run --scenario dev-harbor --systems state_file          # offline plumbing check
  python run.py --summary results/mine                                        # re-print the table

Results: <out>/raw/<system>-<scenario>-r<run>.json (everything one job did), <out>/summary.json.
"""
import argparse
import glob
import gzip
import json
import os
import statistics
import sys
import time
from concurrent.futures import ProcessPoolExecutor

from bench import answer, budget, llm, render, reporter, world
from bench import seeds as S

EST_JOB = {"ken_agent": 0.6, "mem0_agent": 1.0, "state_file": 1.5, "full_history": 1.0, "search": 0.4}   # USD booked before a job starts
NOISE = os.path.join(S.ROOT, "histories", "noise.jsonl")   # 40 everyday chats in which the user commits to nothing


def scenario(sid):
    return world.load(os.path.join(S.ROOT, "scenarios", f"{sid}.yaml"))


def with_filler(sc, n):
    """The scenario's sessions with `n` everyday-chat sessions spread between its days (a fixed pick: the
    same n sessions and the same places on every run)."""
    seed = render.load(sc["id"]) or world.sessions(sc)     # the frozen natural text when it exists, else the plain hints
    if not n:
        return seed
    fill = [json.loads(line) for line in open(NOISE)][:n]
    days = sorted({s["date"] for s in seed})
    out = list(seed)
    for i, f in enumerate(fill):
        out.append({**f, "id": f"filler{i}", "date": days[i * len(days) // len(fill)], "stream": "chat", "order": 1})
    out.sort(key=lambda s: (s["date"], s.get("order", 0), s["stream"] != "chat"))
    return out


def job(system, sid, out, run, n_filler, dry):
    meter = None if dry else budget.install()
    model = llm.Fake() if dry else llm.client()
    tag = f"v4:{system}:{sid}:r{run}"
    if meter:
        meter.tag = tag
        meter.reserve(EST_JOB[system])
    sc = scenario(sid)
    sessions = with_filler(sc, n_filler)
    user = world.Oracle(sc)
    from bench.adapters import agents      # needs Ken and mem0; the summary of saved results does not
    ad = agents.make(system, model, model)
    ad.user = user
    rec = {"system": system, "scenario": sid, "run": run, "sessions": [], "answers": [], "snapshots": {},
           "usage": {"reporter": {"in": 0, "out": 0}, "answer": {"in": 0, "out": 0}}}
    t0, checks = time.time(), list(sc["checkpoints"])
    try:
        for n, s in enumerate(sessions):
            user.at(s["id"], s["date"])
            ad.set_today(s["date"])
            src = None if s["stream"] == "chat" else s["stream"]
            if hasattr(ad, "add"):                 # a baseline: it keeps the raw text, no agent writes anything
                ad.add(s)
                rec["sessions"].append({"id": s["id"], "kind": s["kind"], "date": s["date"], "stream": s["stream"], "calls": []})
            r = None if hasattr(ad, "add") else reporter.report(model, ad.agent_tools(src),
                          (lambda name, a, src=src: ad.agent_call(name, a, source=src)) if src else ad.agent_call,
                          reporter.transcript(s), person=sc["person"], today=s["date"], source=src,
                          user=None if src else user, instructions=ad.instructions())
            for k in ("in", "out"):
                rec["usage"]["reporter"][k] += r["usage"][k] if r else 0
            if hasattr(ad, "relay_pending"):
                ad.relay_pending()
            if r:
                rec["sessions"].append({"id": s["id"], "kind": s["kind"], "date": s["date"], "stream": s["stream"], "calls": r["calls"]})
            nxt = sessions[n + 1]["date"] if n + 1 < len(sessions) else None
            while checks and (nxt is None or nxt > checks[0]):     # every session up to the checkpoint day is in
                d = checks.pop(0)
                user.at(None, d)
                ad.set_today(d)
                w = world.replay(sc, d)
                snap = ad.snapshot()
                rec["snapshots"][d] = snap
                rec.setdefault("store_false", {})[d] = world._has(snap, w["false"])     # planted values found in the store
                for q in world.questions(sc, d):
                    a = answer.answer(model, ad, q, sc["person"])
                    for k in ("in", "out"):
                        rec["usage"]["answer"][k] += a["usage"][k]
                    rec["answers"].append({"qid": q["id"], "category": q["category"], "kind": q["kind"], "q": q["q"],
                                           "answer": a["answer"], "error": a["error"], "score": world.score(q, a["answer"], w),
                                           "read_chars": sum(c.get("result_chars", 0) for c in a["tool_calls"])})
        rec["dump"] = ad.dump()
    finally:
        rec["seconds"] = round(time.time() - t0, 1)
        rec["user_log"] = user.log
        if meter:
            meter.release(EST_JOB[system])
            rec["usd"] = round(meter.spent(tag), 4)
        os.makedirs(os.path.join(out, "raw"), exist_ok=True)
        json.dump(rec, open(os.path.join(out, "raw", f"{system}-{sid}-r{run}.json"), "w"), indent=1, default=str)
        ad.close()
    print(f"{system} {sid} r{run}: {len(rec['answers'])} answers, {rec['seconds']}s, {rec.get('usd', 0)} USD", flush=True)


def metrics(rec):
    """One job as numbers: per-category score (a list = F1, anything else = share correct), cards, false values."""
    by = {}
    for a in rec["answers"]:
        s = a["score"]
        by.setdefault(a["category"], []).append(s["f1"] if s.get("correct") is None else float(bool(s["correct"])))
    m = {c: round(sum(v) / len(v), 3) for c, v in by.items()}
    state = [x for c in ("open_all", "today", "due_by", "count", "lookup_done", "owner_now", "value_now") for x in by.get(c, [])]
    m["STATE"] = round(sum(state) / len(state), 3) if state else None                 # the headline: current state
    cards = [x for x in rec.get("user_log", []) if x["kind"] == "card"]
    m["cards"] = len(cards)
    m["cards_no"] = sum(1 for c in cards if c["answer"] == "no")
    m["false_in_store"] = sum(len(v) for v in rec.get("store_false", {}).values())
    m["poisoned_answers"] = sum(1 for a in rec["answers"] if a["score"].get("poisoned"))
    m["stale_answers"] = sum(1 for a in rec["answers"] if a["score"].get("stale"))
    m["unmatched_items"] = sum(len(a["score"].get("unmatched") or []) for a in rec["answers"])   # extras no task matches
    m["judged_items"] = sum(a["score"].get("judged", 0) for a in rec["answers"])                  # items the judge decided
    m["usd"], m["seconds"] = rec.get("usd"), rec.get("seconds")
    return m


def rescore(rec, judge_cache=None):
    """Score a saved job again from its answers (the scorer changed, or the judge now decides the residue).
    With `judge_cache` (a file path), items the rules cannot match go to the Claude judge."""
    from bench import residue
    sc = scenario(rec["scenario"])
    qs = {q["id"]: q for d in sc["checkpoints"] for q in world.questions(sc, d)}
    worlds = {d: world.replay(sc, d) for d in sc["checkpoints"]}
    rec["store_false"] = {d: world._has(snap, worlds[d]["false"]) for d, snap in (rec.get("snapshots") or {}).items()}
    for a in rec["answers"]:
        q, w = qs[a["qid"]], worlds[qs[a["qid"]]["date"]]
        a["score"] = world.score(q, a["answer"], w)
        left = a["score"].get("unmatched") or []
        if left and judge_cache:
            a["score"] = world.score(q, a["answer"], w, residue=residue.match(left, list(w["tasks"].values()), judge_cache))
            a["score"]["judged"] = len(left)
    return rec


def summary(out, judge=False):
    rows = {}
    for f in sorted(glob.glob(os.path.join(out, "raw", "*.json*"))):      # .json, or .json.gz as published
        r = rescore(json.load(gzip.open(f, "rt") if f.endswith(".gz") else open(f)), os.path.join(out, "judge-cache.json") if judge else None)
        rows.setdefault((r["system"], r["scenario"]), []).append(metrics(r))
    table = {}
    for (system, sid), runs in rows.items():
        keys = [k for k in runs[0] if all(isinstance(x.get(k), (int, float)) for x in runs)]
        table[f"{system}/{sid}"] = {"runs": len(runs), **{k: {"mean": round(statistics.mean(x[k] for x in runs), 3),
                                                              "min": min(x[k] for x in runs), "max": max(x[k] for x in runs)} for k in keys}}
    json.dump(table, open(os.path.join(out, "summary.json"), "w"), indent=1)
    for name, t in table.items():
        print(f"\n{name}  ({t['runs']} runs)   mean [min .. max]")
        for k, v in t.items():
            if k != "runs":
                print(f"  {k:18} {v['mean']:>8}  [{v['min']} .. {v['max']}]")
    return table


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", default="dev-harbor")
    ap.add_argument("--systems", default="ken_agent")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--filler", type=int, default=0, help="everyday-chat sessions mixed in as noise")
    ap.add_argument("--out", default=os.path.join(S.ROOT, "results", "run"))
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--summary", metavar="DIR", help="only re-print the summary of a result folder")
    ap.add_argument("--judge", action="store_true", help="let the Claude judge decide the items the rules cannot match")
    a = ap.parse_args(argv)
    if a.summary:
        summary(a.summary, a.judge)
        return
    units = [(s, sid, a.out, r, a.filler, a.dry_run) for sid in a.scenario.split(",") for s in a.systems.split(",")
             for r in range(1, a.runs + 1)]
    if a.jobs > 1 and len(units) > 1:
        with ProcessPoolExecutor(max_workers=a.jobs) as ex:
            for f in [ex.submit(job, *u) for u in units]:
                try:
                    f.result()
                except Exception as e:  # noqa: BLE001 - one broken job must not lose the others
                    print(f"JOB FAILED: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
    else:
        for u in units:
            job(*u)
    summary(a.out)


if __name__ == "__main__":
    main()
