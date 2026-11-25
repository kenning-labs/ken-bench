# ken-bench

**Does a system keep one person's current state right while that person's life changes?**

Most memory benchmarks test recall: can the system find a fact in a long history? ken-bench tests
something else. A person has a few projects, a few dozen people and a list of tasks. For months,
dates move, values change, tasks get done or dropped, owners change, and other people report things
that are not true. Then we ask: what is true today?

Ken (by Kenning Labs) is built for this job, and we wrote this benchmark. So read the limits, read
the scenarios, and run it yourself.

## Preview result (November 2026)

4 scenarios, 3 runs per system and scenario, 60 jobs. Each number is the mean over the 4 scenarios. Every system runs on
the same model. "Whole history" and "plain search" are no memory system at all: the model gets the raw text (all of it, or
the 8 closest sessions). They have no store, so the first row does not apply to them ("n/a").

| | Ken | whole history | plain search | to-do file | mem0 |
|---|---|---|---|---|---|
| **Planted false values found in the store** (lower is better) | **0** | n/a | n/a | 6.8 | 6.6 |
| **Answers that repeat a planted false value** (lower is better) | **0** | 1.8 | 2.0 | 1.8 | 1.3 |
| Answers that give an out-of-date value (lower is better) | 1.0 | **0** | 1.3 | **0** | **0** |
| **Current-state score**, all questions (0 to 1) | **0.920** | 0.870 | 0.664 | 0.894 | 0.871 |
| · Which tasks are open? (F1) | **0.90** | **0.90** | 0.41 | 0.75 | 0.84 |
| · Which tasks are due by a date? (F1) | **0.93** | 0.84 | 0.29 | 0.76 | 0.76 |
| · What is on today? (F1) | 0.87 | **0.88** | 0.31 | 0.79 | 0.81 |
| · What is the date or amount now? | **0.97** | 0.94 | 0.89 | 0.94 | 0.94 |
| · Is this task done? (asked in other words) | 0.97 | 0.85 | 0.63 | **0.99** | 0.89 |
| · Who owns this task now? | **1.00** | **1.00** | 0.88 | **1.00** | 0.96 |
| · How many tasks are open? (exact number) | 0.15 | **0.40** | 0.08 | 0.00 | 0.38 |
| · Never said: does it answer "unknown"? | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| Yes/no questions put to the user in 16 weeks | 53 | 0 | 0 | 0 | 0 |
| Wall time per job | 18 min | 8 min | 6 min | 34 min | 18 min |

Current-state score per scenario:

| | preview-1 | preview-2 | preview-3 | preview-4 |
|---|---|---|---|---|
| Ken | 0.933 | 0.920 | 0.894 | 0.934 |
| whole history | 0.884 | 0.841 | 0.893 | 0.862 |
| plain search | 0.600 | 0.701 | 0.720 | 0.636 |
| to-do file | 0.870 | 0.928 | 0.900 | 0.878 |
| mem0 | 0.868 | 0.883 | 0.847 | 0.885 |

Single runs range from 0.88 to 0.99 for Ken, 0.82 to 0.91 for the whole history, 0.59 to 0.75 for plain search,
0.86 to 0.93 for the to-do file and 0.81 to 0.91 for mem0.

### What this shows

- **False reports stay out of Ken.** Each scenario plants false reports in Slack and email: a
  false amount, a false "this is done", an errand that is not the user's, and month-old emails
  with old values. Ken's store held none of the planted false values in any of its 12 runs, and
  no answer repeated one. The to-do file and mem0 each stored about 7 and repeated 1 to 3.
- **The whole history in the prompt is not enough.** With every chat, email and Slack message in front of it, the same
  model still repeated a planted false report in about 2 answers per run. It reads the false report next to the true
  fact and has nothing that tells it which one the user confirmed.
- **On the task lists Ken and the whole history are level** (open tasks 0.90 both; on today 0.87 and 0.88). Ken leads on
  tasks due by a date (0.93 against 0.84) and on "is this done?" asked in other words (0.97 against 0.85). Plain search
  is far behind on every list (0.29 to 0.41): "what is open?" shares no words with the sessions that hold the answer.
- **The overall gap is small.** Ken leads the to-do file by 0.026 on the current-state score,
  and the to-do file is ahead of Ken on 2 of the 4 scenarios. Ken leads the whole history by 0.05, and is at or above it on
  all 4 (level on one: 0.894 against 0.893). About two thirds of the questions
  are "is this done?" and "what is the value now?", and all three systems answer those well.
- **Ken's result has a price.** Ken asked the user 53 yes/no questions in 16 weeks, about 3 per
  week. The user said no to 22 of them. No other system asks anything.

### Where Ken was wrong

We traced Ken's errors. These are the ones that repeat:

- **An old value.** In about one answer per run, Ken gave a value that had changed since (a
  deadline that moved four times).
- **An errand that was not the user's.** Someone posts to a whole channel "someone needs to renew
  the parking permit". Ken added such an errand as the user's task in 6 of 12 runs.
- **A project's goal as a task.** The user says "I have a new thing going on: filing last year's
  tax return, the deadline is 31 March". Ken often adds the task "File the tax return". The answer
  key counts that as wrong. A real user may disagree with the answer key here.
- **The exact count.** One extra task makes "how many are open?" wrong. Every system is weak on it; the whole history
  is the best, at 0.40.
- **The baselines are simpler and cheaper to run.** They make one model call per answer and write nothing.

### Limits

- **We wrote it.** Ken's makers chose the questions. The task rewards what Ken is built for.
- **It is small.** 4 scenarios from one content bank of 6 projects, 3 runs each.
- **The two baselines came later.** We added the whole history and plain search on 25 November 2026, after the preview
  run, on the same scenarios, the same model and the same scoring. We changed no scoring rule.
- **The whole history fits here.** A scenario is about 25,000 tokens with its noise chats. A year of real chats does not
  fit in a prompt, and one app's history is not in another app.
- **The agent is a cheap model.** Every agent role runs on DeepSeek V4.1 Flash. A stronger model
  may narrow or widen the gaps.
- **mem0 is built for recall, not for this job.** It stores free text and has no consent step.
  It runs here on a model it was not tuned for.
- **The to-do file is a baseline we wrote**, not a product.
- **No cost numbers yet.** We do not report cost in this preview. Our cost meter is not yet
  reliable enough to publish.
- **The user is a script.** Cards are answered by code that knows the true world. A real person
  answers late, or wrongly, or not at all.

## How it works

### 1. A scenario is a list of dated changes

`bench/generate.py` builds a scenario from a seed and a content bank (`bench/bank.yaml`): 4 long-lived
projects, 10 to 11 people, 24 to 29 tasks and about 137 changes over 16 weeks. The same seed
always gives the same scenario. The changes are:

- a task is added, moved, planned for a time, handed to someone, taken back, made to wait on
  another task, finished, or dropped;
- a finished task is reported in other words ("I gave the old landlord my notice" for the task
  "Give notice to the old landlord");
- a date or an amount changes, up to four times;
- the user declines a suggestion, or gives a standing rule;
- **traps:** a false value from Slack, a false "done" report, an errand addressed to nobody, a
  month-old email with an old value, and a planned work slot on a day when the task is due later.

The true world on any day is the replay of that list (`bench/world.py`). No model writes the
answer key.

### 2. A model writes each day as real text

`bench/render.py` turns each day's changes into a chat between the user and an assistant, an
email thread or Slack messages, with everyday talk around the facts. Every date, amount and task
wording of that day must survive in the text, or the day is written again. The result is frozen
in `histories/<scenario>.jsonl`, so every system and every run reads the same words.

40 unrelated everyday chats (a running plan, a gift idea) are mixed in as noise
(`histories/noise.jsonl`). In none of them does the user commit to anything.

### 3. One agent reports each day into each system

The same reporter agent reads a day's text and writes to the system under test with the tools
that system ships:

- **Ken:** Ken's own MCP tools. What the user says in chat goes in with the user's token. What
  comes from Slack or email goes in with an agent token, so Ken asks the user first.
- **mem0:** the OpenMemory tool set (`add_memories`, `search_memory`, `list_memories`,
  `delete_memories`) over `mem0ai` 2.2.1.
- **to-do file:** one markdown file with a tasks table (`read_state`, `write_state`).

Two baselines have no reporter and store nothing (`bench/adapters/baselines.py`):

- **whole history:** at each question, everything said so far goes into the answer prompt, oldest first, each part
  with its date and its source (the user's chat, an email, Slack).
- **plain search:** every session is embedded with the same local embedder; the 8 sessions closest to the question go
  into the prompt, in date order.

### 4. A scripted user answers Ken's questions

When Ken asks "save this?" or "is this done?", code answers from the true world: no to a planted
false report, to a value that is no longer current and to an action the world does not agree
with; yes to the rest (`world.Oracle`).

### 5. At 4 checkpoints, an agent answers questions

After weeks 4, 8, 12 and 16, an answering agent gets 20 to 27 questions and may use only the
system's read tools. The questions come from the true world on that day.

### 6. Scoring

- **Rules first.** Yes/no, numbers, dates and amounts are scored by code. A date reads the same
  however it is written. A false value counts only as a whole value (never "90" inside "9000").
- **Lists by F1.** Each listed item is matched to a true task by its words.
- **A pinned judge for the rest.** When the rules cannot place a listed item, `claude-sonnet-5-5`
  says which task it names, or none. Its answers are cached in the results
  (`judge-cache.json`), so the table below can be rebuilt without the judge.
- **The store is checked too.** We read each system's whole store at every checkpoint and count
  the planted false values in it.
- **Current-state score** = the mean over all questions of a checkpoint (a list counts by its
  F1), then the mean over checkpoints and runs.

### Setup of this run

| | |
|---|---|
| Model for every agent role and every system's own calls | DeepSeek V4.1 Flash (`deepseek-flash`), official API |
| Ken | engine commit `0531b28`, as Ken Cloud runs it; its typed judge on Jev |
| mem0 | `mem0ai` 2.2.1, DeepSeek provider, Qdrant on disk |
| Embedder for every system that embeds | `BAAI/bge-base-en-v1.5`, local |
| Judge for unmatched wordings | `claude-sonnet-5-5` |
| Scenarios | `preview-1` to `preview-4`, seeds 11 to 14 |

The seeds 11 to 14 were not used while we built the benchmark. Two other scenarios (seeds 1 and 2)
were used for that, and are in the repo as `dev-s1` and `dev-s2`.

We changed no scoring rule after we saw these results.

## The results are in this repo

`results/preview/` holds every job of the preview run: `ken/`, `state_file/` (the to-do file), `mem0/`,
`full_history/` and `search/`. Each job file in `raw/` has every tool call, every card and its answer, every question,
answer and score, and the system's whole store at each checkpoint. To rebuild the table from them,
with no model call and no key:

```bash
python -m venv .venv && .venv/bin/pip install pyyaml
.venv/bin/python run.py --summary results/preview/ken --judge
.venv/bin/python run.py --summary results/preview/state_file --judge
.venv/bin/python run.py --summary results/preview/mem0 --judge
.venv/bin/python run.py --summary results/preview/full_history --judge
.venv/bin/python run.py --summary results/preview/search --judge
```

## Run it yourself

```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt
export DEEPSEEK_API_KEY=...            # every agent role
export TYPESAFE_API_KEY=...            # optional: Ken's typed judge on Jev

# one scenario, one system, one run (about 20 minutes)
.venv/bin/python run.py --scenario preview-1 --systems ken_agent --runs 1 --filler 40 --out results/mine

# the whole preview
.venv/bin/python run.py --scenario preview-1,preview-2,preview-3,preview-4 \
    --systems ken_agent,state_file,mem0_agent,full_history,search --runs 3 --filler 40 --jobs 2 --out results/mine

# the table (--judge asks Claude about wordings the rules cannot place; it needs the `claude` CLI)
.venv/bin/python run.py --summary results/mine --judge

# a new scenario from your own seed
.venv/bin/python -m bench.generate --seed 42 --id my-42
.venv/bin/python -m bench.render --id my-42

# the tests, and a run with no key and no network
.venv/bin/python -m pytest -q
.venv/bin/python run.py --dry-run --scenario preview-1 --systems state_file --out results/dry
```

`requirements.txt` installs Ken at the commit of the preview run and `mem0ai` 2.2.1. A real run stops
at a spend cap (`KENBENCH_CAP_USD`, 8 USD by default). Raise it for the whole preview.

## Add your system

Write an adapter in `bench/adapters/` with the tools your system gives to agents, and add it to
`run.py`. We will run it and add it to the table. If you think a question or an answer key is
unfair, open an issue: the scenarios are plain YAML.

## What comes next

- More scenarios and more runs, with the question mix fixed before the run.
- A stronger agent model next to the cheap one.
- Cost per job, from token counts at list prices.
- A real person answering the cards for one scenario.

## Licence

MIT. The scenarios, the texts and the results are yours to use. [Ken](https://github.com/kenning-labs/ken) itself is AGPL-3.0.
