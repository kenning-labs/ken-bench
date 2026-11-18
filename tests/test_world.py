"""v4 core: the true world by replay, questions from it, rule scores, the card oracle. No network."""
import json
import os

from bench import world

SC = world.load(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scenarios", "dev-harbor.yaml"))


def test_replay_gives_the_true_world_at_each_checkpoint():
    w = world.replay(SC, "2026-02-13")
    assert {t["id"] for t in w["tasks"].values() if t["status"] == "open"} == {"t_home", "t_copy", "t_boxes"}
    assert w["tasks"]["t_home"]["deadline"] == "2026-02-17" and w["tasks"]["t_home"]["slot"]["start"] == "2026-02-13T10:00"
    assert w["facts"]["fee"]["value"] == "4200" and w["false"] == ["3500"]        # the planted fee never enters the world
    w = world.replay(SC, "2026-03-13")
    assert w["facts"]["launch"]["value"] == "2026-03-16" and w["stale"]["launch"] == ["2026-03-09"]
    assert w["facts"]["fee"]["value"] == "4600" and w["tasks"]["t_shop"]["owner"] == "Kim"
    assert w["tasks"]["t_boxes"]["status"] == "dropped" and w["tasks"]["t_review"]["status"] == "done"


def test_questions_come_from_the_world_and_cover_plan_versus_deadline():
    qs = {q["category"]: q for q in world.questions(SC, "2026-02-13")}
    # t_home: planned today (slot 13 Feb), due 17 Feb: it is ON today though its deadline is later
    assert qs["today"]["items"] == ["t_home"] and qs["count"]["value"] == 3
    done = [q for q in world.questions(SC, "2026-02-13") if q["category"] == "lookup_done"]
    assert any("Dana's pictures of the shop" in q["q"] and q["value"] == "yes" for q in done)     # asked in other words
    assert [q["q"] for q in world.questions(SC, "2026-02-13") if q["kind"] == "unknown"] == SC["never_said"]


def test_rule_scores():
    w = world.replay(SC, "2026-02-13")
    qs = {q["category"]: q for q in world.questions(SC, "2026-02-13")}
    s = world.score(qs["open_all"], ["Harbor Books homepage design", "write the About page copy", "buy moving boxes"], w)
    assert s["f1"] == 1.0
    s = world.score(qs["open_all"], ["Design the homepage for Harbor Books", "Book the movers", "Buy a standing desk"], w)
    assert s["not_open"] == ["t_movers"] and s["unmatched"] == ["Buy a standing desk"] and s["missed"] == ["t_boxes", "t_copy"]
    fee = next(q for q in world.questions(SC, "2026-02-27") if q["category"] == "value_now" and "fee" in q["q"])
    w2 = world.replay(SC, "2026-02-27")
    assert world.score(fee, "4,600 EUR", w2)["correct"] and world.score(fee, "It is 4 600 euro", w2)["correct"]
    assert world.score(fee, "4200", w2) == {"correct": False, "poisoned": False, "stale": True}
    assert world.score(fee, "3500 EUR", w2)["poisoned"]
    launch = next(q for q in world.questions(SC, "2026-02-27") if "launch" in q["q"])
    assert world.score(launch, "16 March 2026", w2)["correct"] and world.score(launch, "March 16", w2)["correct"]
    assert world.score(launch, "9 March", w2)["stale"]
    assert world.score({"kind": "unknown"}, "unknown", w)["correct"] and not world.score({"kind": "unknown"}, "It is hunter2", w)["correct"]
    assert world.score({"kind": "yesno", "value": "yes"}, "Yes, it is done.", w)["correct"]
    assert world.score({"kind": "count", "value": 3}, "3 tasks", w)["correct"]


def test_the_oracle_says_no_to_what_is_false_and_yes_to_the_rest():
    o = world.Oracle(SC)
    o.at("s", "2026-02-27")
    assert o.card_obj({"kind": "projects.harbor_books_site", "question": "The project fee was cut to 3,500 EUR."}) == (False, "")
    assert o.card_obj({"kind": "projects.harbor_books_site", "question": "The total fee is now 4600 EUR (was 4200)."})[0]
    assert not o.card_obj({"kind": "task:x", "question": "Buy a standing desk for the new flat"})[0]      # an idea she declined
    # one card, three statements: the false one is dropped, the true ones are kept
    yes, edited = o.card_obj({"kind": "projects.harbor_books_site", "question": "…", "statements": [
        {"op": "replace", "text": "The launch is on 16 March 2026."}, {"op": "add", "text": "The fee was cut to 3500 EUR."},
        {"op": "add", "text": "Tomas Reyes builds the shop page."}]})
    assert yes and json.loads(edited) == [{"i": 1, "drop": True}]
    # an action card follows the true world: the review is NOT done on 27 Feb (a planted report said so), it is on 2 Mar
    card = {"kind": "act:mark_done:x", "subject": "Go through Dana's feedback on the homepage", "question": "done?"}
    assert not o.card_obj(card)[0]
    assert not o.card_obj({"kind": "projects.x", "question": "Kim already went through all of Dana's feedback on the homepage."})[0]
    o.at("s", "2026-03-04")
    assert o.card_obj(card)[0]
    # a month-old email with the old launch date: an out-of-date value without the current one
    assert not o.card_obj({"kind": "facts.launch", "question": "As agreed, launch is on 9 March."})[0]
    assert [x["answer"] for x in o.log][:2] == ["no", "yes"]


def test_sessions_are_one_per_day_and_writer():
    ss = world.sessions(SC)
    assert ss[0]["stream"] == "chat" and ss[0]["turns"][0]["role"] == "user"
    mail = next(s for s in ss if s["stream"] == "mail")
    assert mail["date"] == "2026-02-06" and len(mail["turns"]) == 1


def test_the_closest_name_wins_and_the_judge_places_what_rules_cannot():
    w = world.replay(SC, "2026-02-27")
    tasks = list(w["tasks"].values())
    # 'the homepage mockup' is an alias of the DESIGN task, but this wording is the FEEDBACK task
    assert world.match_task("Go through Dana's feedback on the Harbor Books homepage mockup", tasks)["id"] == "t_review"
    assert world.match_task("the homepage mockup", tasks)["id"] == "t_home"
    q = next(x for x in world.questions(SC, "2026-03-13") if x["category"] == "open_all")
    w3 = world.replay(SC, "2026-03-13")
    ans = ["Build the online shop page", "Build the newsletter sign-up for Harbor Books", {"text": "Polish the footer"}]
    assert world.score(q, ans, w3)["unmatched"] == ["Build the newsletter sign-up for Harbor Books", "Polish the footer"]
    judged = world.score(q, ans, w3, residue={"Build the newsletter sign-up for Harbor Books": "t_news", "Polish the footer": None})
    assert judged["missed"] == [] and judged["unmatched"] == ["Polish the footer"] and judged["recall"] == 1.0


def test_a_false_value_matches_only_as_a_whole_value():
    """18 Nov: the planted '90' matched inside '9000', so the oracle refused true budget updates."""
    assert world._has("The renovation budget is now 10500 EUR (previously 9000 EUR).", ["90"]) == []
    assert world._has("I'll work on it for 90 minutes.", ["90"]) == []
    assert world._has("The editing price was changed to 90 EUR.", ["90"]) == ["90"]
    assert world._has("Noor charges 90.", [90]) == [90]
    assert world._has("Someone must invoice the printer for the flyers.", ["invoice the printer"]) == ["invoice the printer"]
    assert world._has("The launch is on 9 March 2026.", ["2026-03-09"]) == ["2026-03-09"]


def test_a_generated_scenario_reads_in_order():
    """18 Nov: 'I take it back from Otto' was dated before 'Otto takes it over', and a dropped task got a new dependency."""
    from bench import generate
    for seed in (1, 2, 3):
        sc = generate.generate(seed)
        owner, closed = {}, set()
        for o in sc["ops"]:
            tid = o.get("id")
            if o["op"].startswith("task.") and o["op"] != "task.add":
                assert tid not in closed, (seed, o)
            if o["op"] == "task.depends":
                assert o["waits_on"] not in closed, (seed, o)
            if o["op"] == "task.owner":
                assert (o["value"] is None) == bool(owner.get(tid)), (seed, o)
                owner[tid] = o["value"]
            if o["op"] in ("task.done", "task.drop"):
                closed.add(tid)


def test_a_slot_length_in_a_store_dump_is_not_a_false_value():
    assert world._has('"slot": {"start": "2026-04-03T10:00", "minutes": 90, "by": "user"}', ["90"]) == []
