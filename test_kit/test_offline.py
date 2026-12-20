"""Offline checks for sessions, for comparing memories, and for what the gate keeps. No model call: the network is blocked, and replies are stand-ins.

Every conversation here is made up. Run from anywhere:  python3 test_kit/test_offline.py
"""
from __future__ import annotations

import contextlib
import io
import json
import random
import shutil
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest import mock


def no_network(*a, **k):
    raise AssertionError("a model or network call was attempted")


urllib.request.urlopen = no_network
sys.path.insert(0, str(Path(__file__).resolve().parent))
import kit  # noqa: E402
import gate_rules as rules  # noqa: E402

gate = kit.gate
SELECTION = gate.select_and_build_context
WATCHED = [p for p in kit.ROOT.parent.glob("*.py")] + list(kit.LIVE_FILES)
BEFORE = {p: kit.sha(p) for p in WATCHED}

SHOP = [("We sell garden tools. The return window is 14 days.", "Noted: returns within 14 days."),
        ("The shop sign is blue, and we are thinking about green.", "Green suits a garden shop."),
        ("Correction: the return window is 30 days, starting this month.", "Updated: 30 days."),
        ("A customer asks how long they have to send something back. What do I tell them?", "30 days.")]
RULES = "Two house rules. Orders over 100 always ship free. And never call round on money: we lost cents that way."


WORDS = [w.split() for w in (
    "baker gardener pilot nurse tailor sailor painter miner farmer singer", "bought mended painted borrowed hid measured cleaned lost sold carried",
    "lantern ladder kettle saddle violin compass barrel blanket mirror anchor", "attic harbour orchard chapel stable quarry market library cellar meadow",
    "winter breakfast thunder festival sunrise harvest midnight autumn holiday rehearsal")]


def small_talk(n: int) -> list[str]:
    """Messages with no subject in common, so the gate takes none of them for a repeat of another."""
    pick = random.Random(7)
    return ["The {} {} a {} near the {} before the {}.".format(*(pick.choice(ws) for ws in WORDS)) for _ in range(n)]


def exchanges(turns) -> list[dict]:
    return [{"user": u, "reply": r, "files": []} for u, r in turns]


def sent(memory: str, turns, question: str) -> tuple[str, dict]:
    messages, about = kit.what_is_sent(memory, exchanges(turns), question)
    return "\n".join(m["content"] for m in messages[:-1]), about


def nothing(store, user_prompt, **kw):
    """A selection that forgets everything, to compare the gate with."""
    return {"reasoning_messages": [{"role": "user", "content": user_prompt}], "selected_items": [], "historical_superseded_items": [],
            "excluded_records": [], "gate_meta": {}}


def with_nothing():
    """A memory of your own, next to the kit's."""
    return mock.patch.dict(kit.MEMORIES, {"nothing": nothing})


def through_gate(turns: list[str], prompt: str) -> tuple[list[dict], dict]:
    """What the gate sends, and what it notes about it."""
    tmp, got = Path(tempfile.mkdtemp(prefix="test_kit_offline_")), []

    def catch(messages, model="", **kw):
        got.extend(messages)
        return {"model": "none", "assistant_content": "", "assistant_thinking": "", "telemetry": {}, "raw_response": {}}

    try:
        store = kit.SQLiteBlackbox(db_path=tmp / "b.db")
        kit.replay(exchanges([(t, "Noted.") for t in turns]), store, "t", tmp / "log.jsonl")
        with mock.patch.object(gate, "send_chat", catch):
            res = gate.process_prompt(prompt, task_id="t", blackbox=store, log_file=tmp / "log.jsonl")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return got, res["gate_meta"]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="test_kit_offline_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for target, name, value in ((kit, "SESSIONS", self.tmp / "sessions"), (kit, "RUNS", self.tmp / "runs"),
                                    (kit.config, "EXCHANGE_LOG_FILE", self.tmp / "gate_log.jsonl")):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def kit(self, *argv: str, typed: list[str] | None = None) -> tuple[int, str]:
        out, left = io.StringIO(), iter(typed or [])

        def answer(prompt: str = "") -> str:
            out.write(prompt)
            try:
                return next(left)
            except StopIteration:
                raise EOFError from None

        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), mock.patch("builtins.input", answer):
            code = kit.main(list(argv))
        return code, out.getvalue()

    def fill(self, name: str, turns) -> None:
        for u, r in turns:
            kit.capture(name, u, r)

    def model(self, *replies):
        """A stand-in for the model behind the gate. It remembers what it was sent."""
        left, self.seen = iter(replies), []

        def send(messages, model="", **kw):
            self.seen.append("\n".join(m["content"] for m in messages))
            reply = next(left)
            if isinstance(reply, Exception):
                raise reply
            return {"model": model, "assistant_content": reply, "assistant_thinking": "", "telemetry": {}, "raw_response": {}}

        return mock.patch.object(gate, "send_chat", send)


class Sessions(Base):
    def test_it_starts_empty_and_fills_as_you_talk(self):
        with self.model("Noted.", "30 days."):
            code, out = self.kit("talk", "shop", typed=["The return window is 30 days.", "", "What is our return window?", "/quit"])
        self.assertEqual(code, 0, out)
        self.assertIn("Session shop: empty. It fills as you talk.", out)
        self.assertEqual(self.seen[0], "The return window is 30 days.")              # nothing but the first question
        self.assertIn("30 days", self.seen[1].rsplit("What is our", 1)[0])           # the second already has the first
        self.assertEqual(kit.conversations()["shop"],
                         exchanges([("The return window is 30 days.", "Noted."), ("What is our return window?", "30 days.")]))

    def test_it_goes_on_where_it_stopped(self):
        self.fill("shop", SHOP[:1])                                                  # captured by another program
        with self.model("Ok."):
            out = self.kit("talk", "shop", typed=["What is our return window?"])[1]
        self.assertIn("1 exchanges so far", out)
        self.assertIn("14 days", self.seen[0])
        self.fill("shop", [("Correction: the return window is 45 days.", "Ok.")])    # and again, after the gate has used it
        with self.model("Ok."):
            self.kit("talk", "shop", typed=["What is our return window now?"])
        self.assertIn("45 days", self.seen[0])

    def test_a_question_without_a_reply_is_not_captured(self):
        with self.model(kit.OllamaClientError("not running"), "Ok."):
            code, out = self.kit("talk", "shop", typed=["The return window is 99 days.", "What is our return window?"])
        self.assertEqual(code, 0)
        self.assertIn("not captured", out)
        self.assertNotIn("99", self.seen[1])
        self.assertEqual(len(kit.conversations()["shop"]), 1)

    def test_several_lines_at_once(self):
        with self.model("Ok."):
            self.kit("talk", "x", typed=['"""def f():', "", '    return 1"""'])
        self.assertEqual(kit.conversations()["x"][0]["user"], "def f():\n\n    return 1")

    def test_any_memory_can_be_used_to_talk(self):
        self.fill("shop", SHOP[:3])
        for memory, found in (("gate", True), ("nothing", False)):
            with with_nothing(), self.model("Ok."):
                self.kit("talk", "shop", "--memory", memory, typed=[SHOP[3][0]])
            self.assertEqual("30 days" in self.seen[0], found, memory)
        self.assertIs(gate.select_and_build_context, SELECTION)

    def test_it_reads_conversations_had_through_the_gate(self):
        lines = [{"task_id": t, "mode": m, "original_messages": {"user_prompt": u, "assistant_content": "Ok."}}
                 for t, m, u in (("work", "gate", "One."), ("work", "bypass", "Secret."), ("work", "gate", "Two."), ("home", "gate", "Hi."))]
        kit.config.EXCHANGE_LOG_FILE.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
        self.fill("home", [("Mine.", "Ok.")])
        out = self.kit("list")[1]
        self.assertIn("work  (2 exchanges, last: 'Two.')", out)
        self.assertIn("home  (1 exchanges, last: 'Mine.')", out)
        self.assertEqual(self.kit("compare", "work")[0], 0)

    def test_sessions_and_runs_stay_out_of_git(self):
        text = (kit.ROOT.parent / ".gitignore").read_text(encoding="utf-8").split()
        self.assertTrue({"/test_kit/sessions/", "/test_kit/runs/"} <= set(text))

    def test_mistakes_are_explained(self):
        self.assertIn("nothing captured yet", self.kit("list")[1])
        self.fill("one", SHOP[:1])
        self.fill("shop", SHOP)
        for argv, told in ((("compare", "gone"), "There is: one, shop"), (("compare", "one"), "only one exchange"),
                           (("compare", "shop", "--turns", "1"), "numbers from 2 to 4"), (("compare", "shop", "--turns", "x"), "numbers from 2 to 4"),
                           (("compare", "shop", "--memories", "magic"), "--memories takes"), (("talk", "../out"), "letters, digits")):
            code, out = self.kit(*argv)
            self.assertEqual(code, 2, argv)
            self.assertIn(told, out)


class Compare(Base):
    def test_it_shows_what_each_memory_sends_without_a_model(self):
        self.fill("shop", SHOP)
        code, out = self.kit("compare", "shop", "--turns", "all")
        self.assertEqual(code, 0, out)
        self.assertIn("| full | 3 | 4 of 4 |", out)
        self.assertIn("| gate | 3 | 4 of 4 |", out)
        self.assertIn("No model was called", out)
        self.assertEqual(len(list(kit.RUNS.rglob("*.sent.json"))), 6)
        with with_nothing():
            self.assertIn("left out: 'Correction: the return window is 30 days, starting this month.'",
                          self.kit("compare", "shop", "--turns", "all", "--memories", "gate,nothing")[1])

    def test_full_is_the_conversation_as_it_was(self):
        messages, _ = kit.what_is_sent("full", exchanges(SHOP[:2]), "Next?")
        self.assertEqual([(m["role"], m["content"]) for m in messages],
                         [x for u, r in SHOP[:2] for x in (("user", u), ("assistant", r))] + [("user", "Next?")])

    def test_replies_are_compared_without_names(self):
        self.fill("shop", SHOP)
        asked = []

        def ask(messages, model, think):
            asked.append(messages)
            return {"reply": "30 days." if "30 days" in json.dumps(messages) else "I don't know.", "prompt_tokens": 10,
                    "output_tokens": 2, "seconds": 1.0, "num_ctx": 8192}

        with mock.patch.object(kit, "ask", ask), mock.patch.object(kit.random, "sample", lambda items, n: items[::-1]), with_nothing():
            code, out = self.kit("compare", "shop", "--memories", "nothing,gate", "--go", typed=["9", "1"])
        self.assertEqual(code, 0, out)
        before_the_pick = out.split("--- Reply 1 ---")[1].split("That was:")[0]
        self.assertFalse("nothing" in before_the_pick or "gate" in before_the_pick, before_the_pick)
        self.assertIn("That was: gate", out)
        self.assertIn("| nothing | 1 | 0 of 2 | 10 | 1 | 0 of 1 |", out)
        self.assertIn("| gate | 1 | 2 of 2 | 10 | 1 | 1 of 1 |", out)
        self.assertEqual(len(asked), 2)

    def test_only_go_reaches_for_the_model(self):
        self.fill("shop", SHOP)
        with self.assertRaises(AssertionError):
            self.kit("compare", "shop", "--go")

    def test_every_memory_gets_the_same_settings_and_a_window_that_fits(self):
        got = []

        def answer(req, timeout=0):
            got.append(json.loads(req.data)["options"])
            return contextlib.nullcontext(io.BytesIO(b'{"message": {"content": "ok"}}'))

        with mock.patch.object(urllib.request, "urlopen", answer):
            for size in (10, 60000):
                kit.ask([{"role": "user", "content": "x" * size}], "m", False)
            with self.assertRaises(kit.KitError):
                kit.ask([{"role": "user", "content": "x" * 900000}], "m", False)
        self.assertGreaterEqual(got[1].pop("num_ctx"), 20000 + got[1]["num_predict"])
        got[0].pop("num_ctx")
        self.assertEqual(got[0], got[1])


class Gate(Base):
    """What the gate keeps and leaves out, on small conversations."""

    def test_the_last_exchanges_go_along_whatever_the_words(self):
        self.assertIn("30 days", sent("gate", SHOP[:3], SHOP[3][0])[0])

    def test_corrected_values_are_gone_and_the_rest_of_the_message_stays(self):
        talk = [(t, "Fine. " + " ".join(small_talk(20))) for t in small_talk(6)]
        text, _ = sent("gate", SHOP[:3] + talk, "What is our return window, and what do we sell in the shop?")
        self.assertIn("the return window is 30 days", text)
        self.assertNotIn("14 days", text)
        self.assertIn("We sell garden tools.", text)

    def test_the_first_question_gets_nothing_but_itself(self):
        messages, _ = through_gate([], "Hello there.")
        self.assertEqual(messages, [{"role": "user", "content": "Hello there."}])

    def test_messages_that_only_look_alike_are_both_kept(self):
        for first, second in (("Add a save button to the profile page.", "Add a delete button to the profile page."),
                              ("Make the first picture warmer.", "Make the second picture warmer.")):
            self.assertEqual(sent("gate", [(first, "Ok."), (second.upper(), "Ok.")], "Anything?")[1]["missing"], [])

    def test_rules_are_found_by_their_words_and_sent_whole_on_request(self):
        """The gate doesn't look for rules. One in a message is found like anything else; the user's list goes out when asked for, once."""
        ask, rule = "What should the invoice template do?", "never call round on money"
        self.assertNotIn(rule, str(through_gate([RULES] + small_talk(150), ask)[0]))
        self.assertIn(rule, str(through_gate([RULES] + small_talk(150), "Can I call round on money here?")[0]))
        folder = Path(tempfile.mkdtemp(prefix="test_kit_rules_"))
        try:
            with mock.patch.object(rules, "RULES_DIR", folder):
                rules.save("t", {"rules": [{"text": RULES}]})
                self.assertNotIn(rule, str(through_gate(small_talk(20), ask)[0]))
                rules.ONCE.add("t")
                first = through_gate(small_talk(20), ask)[0][0]["content"]
                self.assertTrue(first.startswith(rules.HEADER) and RULES in first, first[:300])
        finally:
            rules.ONCE.discard("t")
            shutil.rmtree(folder, ignore_errors=True)

    def test_a_long_conversation_adds_the_last_exchange_and_little_older_talk(self):
        talk = small_talk(150)
        text, _ = sent("gate", [(t, "Fine.") for t in talk[:-1]] + [(talk[-1], "Here is the poem about rain.")], "Shorten it.")
        self.assertIn(talk[-1], text)
        self.assertIn("Here is the poem about rain.", text)
        self.assertLess(sum(t in text for t in talk), 50)

    def test_a_small_window_gets_less(self):
        turns = [f"The {w} order number {n} ships from the harbour warehouse on Monday." for n, w in enumerate(WORDS[2] * 40)]
        size = []
        for window in (61440, 8192):
            with mock.patch.object(kit.config, "MODEL_WINDOW", window):
                size.append(sum(len(m["content"]) for m in through_gate(turns, "Which orders ship from the harbour warehouse?")[0]))
        self.assertLess(size[1], size[0] / 2)


class ZLast(unittest.TestCase):
    def test_the_gate_and_its_data_are_unchanged(self):
        self.assertEqual([str(p) for p in WATCHED if kit.sha(p) != BEFORE[p]], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
