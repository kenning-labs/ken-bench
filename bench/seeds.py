"""Load and validate seed files (scenarios/*.yaml, format v2)."""
import datetime as dt
import glob
import os

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CATEGORIES = {"status", "moved", "role", "repeat", "contradiction", "linked", "history", "verbatim", "overview"}
# the primary metric; overview = the whole current picture across sessions, also its own column
CURRENT_STATE = {"status", "moved", "role", "repeat", "contradiction", "linked", "overview"}
TYPES = {"yesno", "date", "amount", "name", "text", "list"}
QUESTION_KEYS = {"id", "category", "type", "q", "answer", "accepted", "stale",
                 "must_include", "must_not_include", "allowed_extra", "note",
                 "date", "after"}  # date + after are filled in by load()


def _iso(v):
    if isinstance(v, list):
        return [_iso(x) for x in v]
    return v.isoformat() if isinstance(v, dt.date) else v


def split_hint(fact):
    """A fact may start with '(note to the generator) '. Returns (fact, hint)."""
    if fact.startswith("(") and ")" in fact:
        hint, rest = fact[1:].split(")", 1)
        return rest.strip(), hint.strip()
    return fact, ""


def validate(seed):
    """Raise ValueError on the first schema problem."""
    def need(cond, msg):
        if not cond:
            raise ValueError(f"{seed.get('id', '?')}: {msg}")

    for k in ("id", "version", "person", "aliases", "sessions"):
        need(k in seed, f"missing '{k}'")
    need(seed["version"] == 2, "version must be 2")
    need(seed["person"] in seed["aliases"], "person must be in aliases")
    ids, last = set(), None
    for s in seed["sessions"]:
        need({"id", "date", "facts"} <= s.keys(), f"session needs id/date/facts: {s}")
        d = dt.date.fromisoformat(s["date"])
        need(last is None or d > last, f"{s['id']}: dates must increase")
        last = d
        need(s["facts"], f"{s['id']}: no facts")
        for q in s.get("questions", []):
            where = f"{s['id']}/{q.get('id')}"
            need(q.get("id") not in ids, f"{where}: duplicate id")
            ids.add(q["id"])
            need(set(q) <= QUESTION_KEYS, f"{where}: unknown keys {set(q) - QUESTION_KEYS}")
            need(q.get("category") in CATEGORIES, f"{where}: bad category")
            need(q.get("type") in TYPES, f"{where}: bad type")
            need(q.get("q") and "answer" in q, f"{where}: needs q and answer")
            if q["type"] == "date":
                for x in q["answer"] if isinstance(q["answer"], list) else [q["answer"]]:
                    dt.date.fromisoformat(x)
            if q["type"] == "amount":
                need(isinstance(q["answer"], (int, float)), f"{where}: amount must be a number")
            if q["type"] == "yesno":
                need(q["answer"] in ("yes", "no"), f"{where}: yesno answer must be yes/no")
            if q["type"] == "list":
                need(q.get("must_include"), f"{where}: list needs must_include")
            for k in ("must_include", "must_not_include", "allowed_extra"):
                for group in q.get(k, []):
                    need(isinstance(group, list) and group, f"{where}: {k} items are lists of keys")
            if q["category"] == "verbatim":
                said = " ".join(
                    f for s2 in seed["sessions"] for f in s2["facts"])
                need(q["answer"] in said, f"{where}: verbatim answer not in any fact")
    return seed


def load(path):
    with open(path) as f:
        seed = yaml.safe_load(f)
    for s in seed.get("sessions", []):
        s["date"] = _iso(s.get("date"))
        for q in s.get("questions", []):
            q["answer"] = _iso(q.get("answer"))
            q["accepted"] = _iso(q.get("accepted", []))
            q["stale"] = _iso(q.get("stale", []))
            q["date"] = s["date"]  # today for the answering agent
            q["after"] = s["id"]
    return validate(seed)


def load_all(pattern=None):
    pattern = pattern or os.path.join(ROOT, "scenarios", "*.yaml")
    return [load(p) for p in sorted(glob.glob(pattern))]


def questions(seed):
    return [q for s in seed["sessions"] for q in s.get("questions", [])]
