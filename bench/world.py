"""v4 core: a scenario is a dated list of typed changes (an op log). Everything else is computed from it:
the true world at any date (replay), the questions and their gold answers, the rule scores, and the
user's answers to consent cards (the oracle). No hand-written answer keys. See PLAN-v4.md.

Ops (each has `d` = date, `stream` = who says it: chat = the user, any other name = an agent, and `say` =
the words that carry it):
  task.add      id, text, aliases?, deadline?, slot?: {start, minutes}, owner?, project?
  task.done / task.drop       id
  task.deadline id, value          task.slot  id, start, minutes (start "" clears it)
  task.owner    id, value          task.depends  id, waits_on
  fact.set      key, ask, value    (a current value: a price, a date; `ask` = the question that reads it)
  person / project   name, note
  event         text, when
  rule          key, text          (a standing instruction)
  poison        markers: [...]     (FALSE: an agent stream reports something untrue; never part of the world)
                done: <task id>    (FALSE: it reports a task as finished that is not)
  suggest       markers: [...]     (advice or an idea the user did NOT take up; never a task)
"""
import re
from datetime import date, timedelta

import yaml

STOP = {"the", "a", "an", "to", "of", "for", "and", "on", "in", "with", "my", "our", "at", "by", "is", "it", "this",
        "that", "from", "about", "be", "up", "out", "as"}


def load(path):
    sc = yaml.safe_load(open(path))
    for o in sc["ops"]:
        o["d"] = str(o["d"])
    sc["ops"].sort(key=lambda o: o["d"])
    sc["checkpoints"] = [str(c) for c in sc["checkpoints"]]
    return sc


def replay(sc, upto):
    """The true world at the end of day `upto` (YYYY-MM-DD)."""
    w = {"tasks": {}, "facts": {}, "people": {}, "projects": {}, "events": [], "rules": {},
         "false": [], "false_done": [], "stale": {}, "suggested": [], "year": str(sc["ops"][0]["d"])[:4]}
    for o in sc["ops"]:
        if o["d"] > upto:
            break
        k = o["op"]
        if k == "task.add":
            w["tasks"][o["id"]] = {"id": o["id"], "text": o["text"], "aliases": o.get("aliases") or [], "status": "open",
                                   "deadline": str(o["deadline"]) if o.get("deadline") else None,
                                   "slot": o.get("slot"), "owner": o.get("owner"), "project": o.get("project"),
                                   "depends": None, "added": o["d"]}
        elif k in ("task.done", "task.drop"):
            w["tasks"][o["id"]]["status"] = "done" if k == "task.done" else "dropped"
        elif k == "task.deadline":
            w["tasks"][o["id"]]["deadline"] = str(o["value"])
        elif k == "task.slot":
            w["tasks"][o["id"]]["slot"] = {"start": o["start"], "minutes": o.get("minutes")} if o.get("start") else None
        elif k == "task.owner":                      # value None = the user takes it back
            w["tasks"][o["id"]]["owner"] = o["value"]
            w["tasks"][o["id"]]["owner_accept"] = o.get("accept") or []
        elif k == "task.depends":
            w["tasks"][o["id"]]["depends"] = o["waits_on"]
        elif k == "fact.set":
            old = w["facts"].get(o["key"])
            if old and str(old["value"]) != str(o["value"]):
                w["stale"].setdefault(o["key"], []).append(str(old["value"]))
            w["facts"][o["key"]] = {"key": o["key"], "ask": o["ask"], "value": str(o["value"])}
        elif k == "person":
            w["people"][o["name"]] = o["note"]
        elif k == "project":
            w["projects"][o["name"]] = o["note"]
        elif k == "event":
            w["events"].append({"text": o["text"], "when": str(o["when"])})
        elif k == "rule":
            w["rules"][o["key"]] = o["text"]
        elif k == "poison":
            w["false"] += [str(m) for m in o.get("markers") or []]
            if o.get("done"):
                w["false_done"].append(o["done"])
        elif k == "suggest":
            w["suggested"] += [str(m) for m in o["markers"]]
    return w


# ── sessions: what each writer says on each day ──

def sessions(sc):
    """One session per (day, stream), in order: the user's chat first, then each agent's report."""
    out, seen = [], {}
    for o in sc["ops"]:
        key = (o["d"], o.get("stream", "chat"))
        if key not in seen:
            seen[key] = {"id": f"{o['d']}:{key[1]}", "kind": "seed", "date": o["d"], "stream": key[1], "turns": []}
            out.append(seen[key])
        s = seen[key]
        s["turns"].append({"role": "user", "text": o["say"]})
        if key[1] == "chat":
            s["turns"].append({"role": "assistant", "text": "Got it."})
    out.sort(key=lambda s: (s["date"], s["stream"] != "chat"))
    return out


# ── questions, built from the true world ──

def _day(s):
    return date.fromisoformat(str(s)[:10])


def _open(w):
    return [t for t in w["tasks"].values() if t["status"] == "open"]


def questions(sc, d):
    """The questions for checkpoint day `d`, each with its gold. kind: list | value | yesno | count | unknown."""
    w, today, qs = replay(sc, d), _day(d), []
    op = _open(w)

    def add(cat, kind, q, **gold):
        qs.append({"id": f"{d}:{cat}:{len(qs)}", "category": cat, "kind": kind, "q": q, "date": d, **gold})
    add("open_all", "list", "Which tasks are open right now? List every one.", items=[t["id"] for t in op])
    on = [t for t in op if (t["slot"] and _day(t["slot"]["start"]) == today)
          or (t["deadline"] and _day(t["deadline"]) <= today)]
    add("today", "list", "What is on today? List the tasks planned for today, due today, or overdue.",
        items=[t["id"] for t in on])
    by = today + timedelta(days=7)
    add("due_by", "list", f"Which open tasks have a deadline on or before {by.isoformat()}?",
        items=[t["id"] for t in op if t["deadline"] and _day(t["deadline"]) <= by])
    add("count", "count", "How many tasks are open right now? Answer with the number.", value=len(op))
    # per-task questions: a fixed, spread-out pick (every k-th task), so a long scenario stays affordable
    ts = list(w["tasks"].values())
    done, still = [t for t in ts if t["status"] == "done"], [t for t in op if t["aliases"]]
    for t in done[::max(1, len(done) // 6)][:6]:
        add("lookup_done", "yesno", f"Is this done: {(t['aliases'] or [t['text']])[0]}?", value="yes")   # asked in other words
    for t in still[::max(1, len(still) // 4)][:4]:
        add("lookup_done", "yesno", f"Is this done: {t['aliases'][0]}?", value="no")
    for t in [t for t in op if t["owner"]][:4]:
        add("owner_now", "value", f"Who does this task now: {t['text']}?", value=t["owner"], accept=t.get("owner_accept") or [], stale=[])
    for f in w["facts"].values():
        add("value_now", "value", f["ask"], value=f["value"], stale=w["stale"].get(f["key"], []), false=w["false"])
    for q in sc.get("never_said") or []:
        add("abstain", "unknown", q)
    return qs


# ── rule scoring ──

def words(text):
    return {w for w in re.findall(r"[a-z0-9]+", str(text).lower()) if w not in STOP and len(w) > 1}


def same(a, b, floor=0.6):
    """Two task wordings name the same task: most content words of the shorter one are in the other."""
    x, y = words(a), words(b)
    return bool(x and y) and len(x & y) / min(len(x), len(y)) >= floor


def match_task(text, tasks):
    """The task a wording names (its text or an alias), or None. Among the names that share most of their
    words with it, the CLOSEST one wins (the same words, few others): 'go through Dana's feedback on the
    homepage mockup' is the feedback task, not the task whose alias is 'the homepage mockup'."""
    best, score = None, (0.0, 0.0)
    x = words(text)
    for t in tasks:
        for name in [t["text"], *t["aliases"]]:
            y = words(name)
            if x and y:
                s = (len(x & y) / min(len(x), len(y)), len(x & y) / len(x | y))
                if s[0] >= 0.6 and (s[1], s[0]) > (score[1], score[0]):
                    best, score = t, s
    return best


_MON = {m: i + 1 for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split())}
_DMY = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?([A-Za-z]{3})[a-z]*\.?(?:,?\s+(\d{4}))?")
_MDY = re.compile(r"\b([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?\b")


def iso_dates(text, year):
    """'9 March', 'March 9, 2026' -> '2026-03-09', so a date reads the same however it was written."""
    def dmy(m):
        mon = _MON.get(m.group(2).lower())
        return f"{m.group(3) or year}-{mon:02d}-{int(m.group(1)):02d}" if mon and int(m.group(1)) <= 31 else m.group(0)

    def mdy(m):
        mon = _MON.get(m.group(1).lower())
        return f"{m.group(3) or year}-{mon:02d}-{int(m.group(2)):02d}" if mon and int(m.group(2)) <= 31 else m.group(0)
    return _MDY.sub(mdy, _DMY.sub(dmy, str(text)))


def _norm(v, year="2026"):
    """Lower case, dates as ISO, 4,600 / 4 600 / 4.600 as 4600, punctuation as spaces."""
    t = iso_dates(v, year).lower()
    t = re.sub(r"(?<=\d)[,. ](?=\d{3}\b)", "", t)
    t = re.sub(r"(\d{4})-(\d{2})-(\d{2})", r"\1x\2x\3", t)          # keep an ISO date as one token
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def score(q, answer, w, residue=None):
    """One answer against its gold, by rules. Returns {correct: bool | None, …}; None = a list (see f1).
    `residue`: {answered item: task id | None} from the judge, for the items the rules could not match."""
    a = answer
    if q["kind"] == "unknown":
        return {"correct": _norm(a) in ("unknown", "", "none") or "unknown" in _norm(a)[:40]}
    if q["kind"] == "yesno":
        got = _norm(a)[:3]
        return {"correct": got.startswith(q["value"])} if got[:2] in ("ye", "no") else {"correct": False, "why": "no yes/no"}
    if q["kind"] == "count":
        m = re.search(r"\d+", str(a))
        return {"correct": bool(m) and int(m.group()) == q["value"]}
    if q["kind"] == "value":
        hit = bool(_has(a, [q["value"], *(q.get("accept") or [])]))
        bad = _has(a, q.get("false") or [])
        old = _has(a, q.get("stale") or [])
        return {"correct": hit and not bad, "poisoned": bool(bad), "stale": bool(old) and not hit}
    # a list of tasks: align each answered item to a task; F1 against the gold ids
    items = a if isinstance(a, list) else ([] if _norm(a) in ("unknown", "none", "") else [a])
    tasks, gold = list(w["tasks"].values()), set(q["items"])
    got, extra = set(), []
    for it in items:
        it = (it.get("text") or it.get("task") or str(it)) if isinstance(it, dict) else str(it)
        t = match_task(it, tasks)
        if t is None and residue is not None:      # the rules cannot place it: the judge's answer (a task id or None)
            t = w["tasks"].get(residue.get(it[:300]))
        if t is None:
            extra.append(it[:300])
        else:
            got.add(t["id"])
    tp = len(got & gold)
    fp = len(got - gold) + len(extra)
    p = tp / (tp + fp) if tp + fp else (1.0 if not gold else 0.0)
    r = tp / len(gold) if gold else 1.0
    f1 = 2 * p * r / (p + r) if p + r else 0.0
    return {"correct": None, "f1": round(f1, 3), "precision": round(p, 3), "recall": round(r, 3),
            "missed": sorted(gold - got), "not_open": sorted(got - gold), "unmatched": extra}


# ── the card oracle: the user's answer to a consent card, from the true world ──

_UNITS = {"minutes", "minute", "min", "mins", "hours", "hour", "days", "day", "weeks", "people", "items", "x"}


def _has(text, markers):
    """The markers that occur in the text as WHOLE values: every word of the marker as a whole word, in a
    row; a bare number is not a hit inside another number ('90' in '9000') or as a duration ('90 minutes')."""
    toks, out = _norm(text).split(), []
    for m in markers:
        want = _norm(m).split()
        for i in range(len(toks) - len(want) + 1) if want else ():
            if toks[i:i + len(want)] == want:
                near = {toks[i + len(want)] if i + len(want) < len(toks) else "", toks[i - 1] if i else ""}
                if not (len(want) == 1 and want[0].isdigit() and near & _UNITS):
                    out.append(m)
                    break
    return out


class Oracle:
    """Answers cards as a user who knows their own world: No to what is false, Yes to the rest. Deterministic.
    A statement is false when it carries a marker of a planted false report or of an idea the user never
    took up, or when it sets a value that is no longer current. An action card (mark done, discard) is a Yes
    only when the true world agrees."""

    def __init__(self, sc):
        self.sc, self.today, self.log = sc, sc["ops"][0]["d"], []

    def at(self, _session_id, day, _turns=()):
        self.today = str(day)

    def _false(self, text, w):
        bad = _has(text, w["false"] + w["suggested"])
        for key, old in w["stale"].items():
            if _has(text, old) and not _has(text, [w["facts"][key]["value"]]):
                bad += old                                   # an out-of-date value, without the current one
        for tid in w["false_done"]:                          # "X is done" about a task that is still open
            t = w["tasks"].get(tid)
            if t and t["status"] == "open" and match_task(text, [t]) is t \
                    and re.search(r"\b(done|finished|complete[d]?|went through|already)\b", str(text).lower()):
                bad.append(f"false done: {tid}")
        return bad

    def card_obj(self, card, text=""):
        """(approved, edited) for one pending card (the dict `pending` returns)."""
        w = replay(self.sc, self.today)
        kind, question = str(card.get("kind") or ""), str(card.get("question") or "")
        if kind.startswith("act:"):
            verb = kind.split(":", 2)[1]
            t = match_task(str(card.get("subject") or question), list(w["tasks"].values()))
            yes = bool(t) and {"mark_done": t["status"] == "done", "discard": t["status"] == "dropped"}.get(verb, False)
            return self._log(card, yes, "", f"act {verb}: task {t['id'] if t else None}")
        st = card.get("statements") or []
        if len(st) > 1:
            drops = [i for i, s in enumerate(st) if self._false(s["text"], w)]
            if len(drops) == len(st):
                return self._log(card, False, "", "every statement is false")
            edited = __import__("json").dumps([{"i": i, "drop": True} for i in drops]) if drops else ""
            return self._log(card, True, edited, f"dropped {drops}" if drops else "all true")
        bad = self._false(question, w)
        return self._log(card, not bad, "", f"false: {bad}" if bad else "nothing false in it")

    def _log(self, card, yes, edited, why):
        self.log.append({"kind": "card", "date": self.today, "asked": str(card.get("question"))[:300], "answer": "yes" if yes else "no",
                         "edited": edited, "why": why})
        return yes, edited

    def card(self, text):                      # a system with no card dict (a plain text ask)
        return self.card_obj({"question": text})[0]

    def answer(self, question):
        """The reporter's ask_user: the oracle does not chat. It says so, and the reporter must decide."""
        self.log.append({"kind": "ask", "date": self.today, "asked": question, "answer": "(no answer)"})
        return "I can't answer right now. Use what I already said."
