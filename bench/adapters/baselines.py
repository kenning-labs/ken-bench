"""Two baselines with no memory system at all, for ken-bench's own scenarios. They get every session's text and the
same answering model, prompt and rules as every other system.

  full_history   everything said so far goes into the answer prompt, oldest first, each part with its date and where
                 it came from (the user's chat, an email, Slack).
  search         plain search: every session is embedded once (the same local embedder); the TOP_K sessions closest
                 to the question go into the prompt, in date order.

No reporter agent runs for these: nothing is written, so there is nothing to consent to and no card.
snapshot() is the raw history. It holds every planted false report by definition, so "false values in the store"
says nothing for a baseline; "answers that repeat a false value" is the measure that counts for them."""
from .. import llm
from . import Base

TOP_K = 8


def block(s):
    where = {"chat": "chat with the user", "mail": "the user's email", "slack": "the user's Slack"}.get(s.get("stream", "chat"), s.get("stream", "chat"))
    return f"### {s['date']} ({where})\n" + "\n".join(f"{t['role']}: {t['text']}" for t in s["turns"])


class FullHistory(Base):
    name = "full_history"

    def __init__(self, **_):
        self.sessions, self.user, self.cardlog = [], None, []

    def set_today(self, date):
        pass

    def add(self, session):
        self.sessions.append(session)

    def pick(self):
        return self.sessions

    def before_answer(self, q):
        self.q = q

    def context(self):
        return "Everything that was said, oldest first:\n\n" + "\n\n".join(block(s) for s in self.pick())

    def snapshot(self):
        return "\n\n".join(block(s) for s in self.sessions)

    def dump(self):
        return {"sessions": len(self.sessions)}


class Search(FullHistory):
    name = "search"

    def __init__(self, **_):
        super().__init__()
        self.vecs = []

    def add(self, session):
        self.sessions.append(session)
        self.vecs.append(llm.local_embed([block(session)[:3000]])[0])      # one session at a time: small memory

    def pick(self):
        if len(self.sessions) <= TOP_K:
            return self.sessions
        qv = llm.local_embed([self.q["q"]])[0]
        score = [sum(a * b for a, b in zip(qv, v)) for v in self.vecs]
        return [self.sessions[i] for i in sorted(sorted(range(len(self.sessions)), key=lambda i: -score[i])[:TOP_K])]
