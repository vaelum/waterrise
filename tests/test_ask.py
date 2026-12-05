"""Questions with options in a comment thread (p-ztka5f s1-5, amos
2026-12-05): `waterrise reply … --option A --option B`, answered with a click
in the page, the pick coming back as the user's next message."""

import json

from tests.test_chat import agent_work, send
from tests.test_planning import run
from tests.test_planning_service import put, repo, server, state  # noqa: F401 (fixtures)
from waterrise import answers, client


def thread(port, cid):
    _, item = client.call(port, "GET", "/api/r/demo/item/p-4k7x2m")
    return next(c for c in item["answers"]["comments"] if c["id"] == cid)


def pick(port, cid, body):
    return client.call(port, "POST", f"/api/r/demo/comment/p-4k7x2m/{cid}", body)


def test_the_agent_asks_and_the_user_picks(server, repo, capsys):
    cid = send(server, "Which colour should the button be?")
    assert run(repo, "reply", "p-4k7x2m", cid, "Which one?", "--option", "Blue", "--option", "Green") == 0
    msg = thread(server, cid)["replies"][-1]
    assert msg["ask"] == {"options": ["Blue", "Green"], "multiple": False} and msg["by"] == "agent"
    assert agent_work(repo, capsys) == [], "a question waits on the user"
    status, body = pick(server, cid, {"pick": [1]})
    assert status == 200 and body["waits_on"] == "agent"
    answer = thread(server, cid)["replies"][-1]
    assert answer["by"] == "user" and answer["text"] == "Picked: Green"
    assert answer["picked"] == [1] and answer["question"] == 0
    work = agent_work(repo, capsys)
    assert [w["local"] for w in work] == [cid]
    capsys.readouterr()
    run(repo, "status", "p-4k7x2m")
    assert "Picked: Green" in capsys.readouterr().out


def test_a_pick_must_fit_the_question(server, repo):
    cid = send(server, "What next?")
    assert pick(server, cid, {"pick": [0]})[0] == 409, "no question asked"
    run(repo, "reply", "p-4k7x2m", cid, "Which?", "--option", "A", "--option", "B", "--option", "C")
    assert pick(server, cid, {"pick": [3]})[0] == 400
    assert pick(server, cid, {"pick": [0, 1]})[0] == 400, "one option only"
    assert pick(server, cid, {"pick": []})[0] == 400
    assert pick(server, cid, {"pick": ["0"]})[0] == 400
    assert pick(server, cid, {"pick": [True]})[0] == 400
    assert pick(server, cid, {"pick": [2], "text": "and soon"})[0] == 200
    assert thread(server, cid)["replies"][-1]["text"] == "Picked: C\n\nand soon"
    assert pick(server, cid, {"pick": [1]})[0] == 409, "answered already"


def test_multiple_choice_and_own_words(server, repo):
    cid = send(server, "Which platforms?")
    run(repo, "reply", "p-4k7x2m", cid, "Which ones?", "--option", "Linux", "--option", "Windows",
        "--option", "macOS", "--multiple")
    assert pick(server, cid, {"pick": [2, 0]})[0] == 200
    assert thread(server, cid)["replies"][-1]["text"] == "Picked: Linux, macOS"
    # Own words answer a question as well: it takes no pick after them.
    run(repo, "reply", "p-4k7x2m", cid, "And?", "--option", "Now", "--option", "Later")
    assert pick(server, cid, {"text": "Neither, next week."})[0] == 200
    assert pick(server, cid, {"pick": [0]})[0] == 409


def test_reply_refuses_a_question_that_cannot_be_asked(server, repo, capsys):
    cid = send(server, "?")
    assert run(repo, "reply", "p-4k7x2m", cid, "Q", "--option", "only one") == 1
    assert run(repo, "reply", "p-4k7x2m", cid, "Q", "--multiple") == 1
    assert run(repo, "reply", "p-4k7x2m", cid, "Q", "--option", "A", "--option", "A") == 1
    assert run(repo, "reply", "p-4k7x2m", cid, "Q", "--option", "A", "--option", " ") == 1
    many = [x for n in range(answers.ASK_MAX + 1) for x in ("--option", f"o{n}")]
    assert run(repo, "reply", "p-4k7x2m", cid, "Q", *many) == 1
    assert thread(server, cid).get("replies") in (None, [])


def test_the_open_question_is_the_last_one_unanswered():
    c = {"replies": [{"by": "agent", "text": "?", "ask": {"options": ["a", "b"]}},
                     {"by": "user", "text": "a"},
                     {"by": "agent", "text": "and?", "ask": {"options": ["c", "d"], "multiple": True}},
                     {"by": "agent", "text": "one more thing"}]}
    assert answers.open_question(c) == (2, {"options": ["c", "d"], "multiple": True})
    c["replies"].append({"by": "user", "text": "hm"})
    assert answers.open_question(c) is None
    assert answers.ask_line({"ask": {"options": ["x", "y"]}}) == " [options: x | y]"
    assert answers.ask_line({"text": "plain"}) == ""
    assert json.dumps(answers.pick_message({"replies": [{"by": "agent", "ask": {"options": ["x", "y"]}}]}, [1]))
