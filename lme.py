"""LongMemEval (Wu et al., 2024; github.com/xiaowu0162/LongMemEval, MIT) on Ken and on two baselines, all on one
answering model. One question = its own history = its own fresh store.

  ken      the reporter agent reads each session, oldest first, on its date, and writes to Ken with Ken's own tools;
           the answering agent then answers with Ken's read tools. No user exists in this benchmark, so EVERY card
           Ken raises is approved, and the count is reported.
  full     the benchmark's own baseline: the whole history in the prompt (the official prompt, no chain-of-thought).
  search   plain search: every round (a user turn and the reply) is embedded; the 10 closest to the question go in
           the same prompt, in date order.

  python lme.py run   --data data/longmemeval/longmemeval_oracle.json --types knowledge-update --systems ken,full,search --out results/lme-ku-oracle
  python lme.py judge --data ... --out results/lme-ku-oracle      # the official judge: gpt-4o-2024-08-06, the official prompts
  python lme.py table --out results/lme-ku-oracle

Fixed before any question was read: prompts/reporter.md (section "chat"), prompts/lme_answer.md, top-k = 10.
"""
import argparse
import glob
import json
import os
import re
import sys
import time
from concurrent.futures import ProcessPoolExecutor

from bench import answer, budget, llm, reporter
from bench.lme_judge import JUDGE_MODEL, get_anscheck_prompt

PERSON = "the user"
TOP_K = 10
FULL = ("I will give you several history chats between you and a user. Please answer the question based on the relevant "
        "chat history.\n\n\nHistory Chats:\n\n{}\n\nCurrent Date: {}\nQuestion: {}\nAnswer:")      # the official prompt
EST = {"ken": 0.6, "full": 0.06, "search": 0.02}       # USD booked before one question starts


def iso(d):
    """'2023/05/25 (Thu) 20:21' -> ('2023-05-25', '2023-05-25T20:21')"""
    m = re.match(r"(\d{4})/(\d{2})/(\d{2}) \(\w+\) (\d{2}):(\d{2})", d)
    day = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    return day, f"{day}T{m.group(4)}:{m.group(5)}"


def sessions(q):
    """The question's history, oldest first: [{id, date (ISO day), at, raw_date, turns [{role, text}]}]."""
    out = [{"id": sid, "date": iso(d)[0], "at": iso(d)[1], "raw_date": d, "turns": [{"role": t["role"], "text": t["content"]} for t in s]}
           for sid, d, s in zip(q["haystack_session_ids"], q["haystack_dates"], q["haystack_sessions"])]
    return sorted(out, key=lambda s: s["at"])


def history_text(chunks):
    return "".join(f"\n### Session {i + 1}:\nSession Date: {c['raw_date']}\nSession Content:\n{c['text']}\n" for i, c in enumerate(chunks))


class ApproveAll:
    """No user exists in LongMemEval: every card is a yes. The log is the count we report."""

    def __init__(self):
        self.log = []

    def at(self, *_):
        pass

    def card(self, text):
        self.log.append(text)
        return True


def one(system, q, model):
    ss, rec = sessions(q), {"question_id": q["question_id"], "question_type": q["question_type"], "system": system,
                             "usage": {"in": 0, "out": 0}, "cards": 0}

    def use(u):
        for k in ("in", "out"):
            rec["usage"][k] += u.get(k, 0)

    qday = iso(q["question_date"])[0]
    if system == "ken":
        from bench.adapters import agents
        ad = agents.make("ken_agent", model, model)
        ad.user = ApproveAll()
        try:
            rec["sessions"] = []
            for s in ss:
                ad.set_today(s["date"])
                r = reporter.report(model, ad.agent_tools(None), ad.agent_call, reporter.transcript(s), person=PERSON, today=s["date"],
                                    instructions=ad.instructions(), section="chat")
                use(r["usage"])
                ad.relay_pending()
                rec["sessions"].append({"id": s["id"], "date": s["date"], "calls": r["calls"]})
            ad.set_today(qday)
            a = answer.answer(model, ad, {"q": q["question"], "date": qday}, PERSON, prompt="lme_answer")
            use(a["usage"])
            rec.update(hypothesis=a["answer"] if isinstance(a["answer"], str) else json.dumps(a["answer"]), error=a["error"],
                       reads=[{"name": c["name"], "args": c["args"], "result": c["result"]} for c in a["tool_calls"]],
                       cards=len(ad.user.log), card_log=ad.user.log, store=ad.snapshot())
        finally:
            ad.close()
        return rec
    rounds = []                                                  # one chunk = a session (full) or a round (search)
    for s in ss:
        if system == "full":
            rounds.append({"raw_date": s["raw_date"], "text": "\n".join(f"{t['role']}: {t['text']}" for t in s["turns"])})
            continue
        buf = []
        for t in s["turns"]:
            if t["role"] == "user" and buf:
                rounds.append({"raw_date": s["raw_date"], "text": "\n".join(buf)})
                buf = []
            buf.append(f"{t['role']}: {t['text']}")
        if buf:
            rounds.append({"raw_date": s["raw_date"], "text": "\n".join(buf)})
    if system == "search" and len(rounds) > TOP_K:
        vecs = llm.local_embed([q["question"]] + [c["text"][:2000] for c in rounds])
        score = [sum(a * b for a, b in zip(vecs[0], v)) for v in vecs[1:]]
        keep = sorted(sorted(range(len(rounds)), key=lambda i: -score[i])[:TOP_K])          # the top k, back in date order
        rounds = [rounds[i] for i in keep]
    r = model.chat([{"role": "user", "content": FULL.format(history_text(rounds), q["question_date"], q["question"])}])
    use(r["usage"])
    rec.update(hypothesis=r["content"] or "", error=None, chunks=len(rounds))
    return rec


def job(system, q, out, dry):
    path = os.path.join(out, "raw", system, q["question_id"] + ".json")
    if os.path.exists(path):
        return f"{system} {q['question_id']}: kept"
    meter = None if dry else budget.install()
    tag = f"lme:{system}:{q['question_id']}"
    if meter:
        meter.tag = tag
        meter.reserve(EST[system])
    t0 = time.time()
    try:
        rec = one(system, q, llm.Fake() if dry else llm.client())
    except budget.BudgetStop:
        raise
    except Exception as e:                                       # one broken question must not stop the run; it is an error row
        rec = {"question_id": q["question_id"], "question_type": q["question_type"], "system": system, "hypothesis": "",
               "error": f"{type(e).__name__}: {e}", "usage": {"in": 0, "out": 0}, "cards": 0}
    finally:
        if meter:
            meter.release(EST[system])
    rec["seconds"] = round(time.time() - t0, 1)
    if meter:
        rec["usd"] = round(meter.spent(tag), 4)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    json.dump(rec, open(path, "w"), indent=1, default=str)
    return f"{system} {q['question_id']}: {rec['seconds']}s, cards {rec['cards']}" + (f", ERROR {rec['error'][:80]}" if rec.get("error") else "")


def load(path, types, limit, sample=0, seed=0):
    """`sample`: that many questions, drawn with `seed` from the questions sorted by id, so anyone draws the same ones."""
    qs = [q for q in json.load(open(path)) if not types or q["question_type"] in types]
    if sample:
        import random
        qs = sorted(random.Random(seed).sample(sorted(qs, key=lambda q: q["question_id"]), sample), key=lambda q: q["question_id"])
    return qs[:limit] if limit else qs


def judge(args):
    """The official judge call, one per answer; labels are saved next to the answers and never asked twice."""
    import httpx
    key = os.environ["OPENAI_API_KEY"]
    ref = {q["question_id"]: q for q in json.load(open(args.data))}
    n = spent_in = spent_out = 0
    for f in sorted(glob.glob(os.path.join(args.out, "raw", "*", "*.json"))):
        rec = json.load(open(f))
        if "label" in rec or rec.get("error"):
            continue
        q = ref[rec["question_id"]]
        prompt = get_anscheck_prompt(q["question_type"], q["question"], q["answer"], rec["hypothesis"], abstention="_abs" in q["question_id"])
        for attempt in range(4):
            r = httpx.post("https://api.openai.com/v1/chat/completions", headers={"Authorization": f"Bearer {key}"}, timeout=60,
                           json={"model": JUDGE_MODEL, "messages": [{"role": "user", "content": prompt}], "n": 1, "temperature": 0, "max_tokens": 10})
            if r.status_code == 200:
                break
            if r.status_code not in (429, 500, 502, 503) or attempt == 3:
                sys.exit(f"judge failed: HTTP {r.status_code} {r.text[:200]}")
            time.sleep(2 ** attempt)
        body = r.json()
        rec["label"] = "yes" in body["choices"][0]["message"]["content"].strip().lower()
        rec["judge"] = body["model"]
        spent_in, spent_out, n = spent_in + body["usage"]["prompt_tokens"], spent_out + body["usage"]["completion_tokens"], n + 1
        json.dump(rec, open(f, "w"), indent=1, default=str)
    print(f"judged {n} answers with {JUDGE_MODEL}: {spent_in} tokens in, {spent_out} out")


def table(args):
    rows = {}
    for f in sorted(glob.glob(os.path.join(args.out, "raw", "*", "*.json"))):
        r = json.load(open(f))
        rows.setdefault(r["system"], []).append(r)
    for system, rs in rows.items():
        done = [r for r in rs if "label" in r]
        by = {}
        for r in done:
            k = "abstention" if r["question_id"].endswith("_abs") else r["question_type"]
            by.setdefault(k, []).append(r["label"])
        print(f"{system}: {sum(r['label'] for r in done)}/{len(done)} correct ({100 * sum(r['label'] for r in done) / max(1, len(done)):.1f}%)"
              f" | errors {sum(bool(r.get('error')) for r in rs)} | not judged {len(rs) - len(done) - sum(bool(r.get('error')) for r in rs)}"
              f" | cards {sum(r.get('cards', 0) for r in rs)} | tokens in {sum(r['usage']['in'] for r in rs):,} out {sum(r['usage']['out'] for r in rs):,}"
              f" | usd {sum(r.get('usd', 0) for r in rs):.2f} | seconds/question {sum(r.get('seconds', 0) for r in rs) / max(1, len(rs)):.0f}")
        for k, v in sorted(by.items()):
            print(f"    {k}: {sum(v)}/{len(v)} ({100 * sum(v) / len(v):.1f}%)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["run", "judge", "table"])
    ap.add_argument("--data", default="data/longmemeval/longmemeval_oracle.json")
    ap.add_argument("--types", default="")
    ap.add_argument("--systems", default="ken,full,search")
    ap.add_argument("--out", required=True)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--sample", type=int, default=0, help="a random sample of this many questions")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if a.cmd == "judge":
        return judge(a)
    if a.cmd == "table":
        return table(a)
    qs = load(a.data, set(filter(None, a.types.split(","))), a.limit, a.sample, a.seed)
    units = [(s, q, a.out, a.dry_run) for s in a.systems.split(",") for q in qs]
    print(f"{len(qs)} questions x {a.systems}: {len(units)} units", flush=True)
    with ProcessPoolExecutor(max_workers=a.jobs) as pool:
        for line in pool.map(job, *zip(*units)):
            print(line, flush=True)


if __name__ == "__main__":
    main()
