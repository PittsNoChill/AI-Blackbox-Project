"""Offline checks for sessions, for comparing memories, and for the two experimental ones (v5 conflict scope and open
memory). No model call: the network is blocked, and replies are stand-ins.

Every conversation here is made up. Run from anywhere:  python3 test_kit/test_offline.py
"""
from __future__ import annotations

import contextlib
import io
import json
import random
import re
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
import stage7_v5_followup  # noqa: E402

gate, open_memory = kit.gate, kit.open_memory
SELECTION = gate.select_and_build_context
V5 = stage7_v5_followup.select_and_build_context       # an earlier version of the gate, which leaves more out
WATCHED = [p for p in kit.ROOT.parent.glob("*.py")] + list(kit.LIVE_FILES)
BEFORE = {p: kit.sha(p) for p in WATCHED}

SHOP = [("We sell garden tools. The return window is 14 days.", "Noted: returns within 14 days."),
        ("The shop sign is blue, and we are thinking about green.", "Green suits a garden shop."),
        ("Correction: the return window is 30 days, starting this month.", "Updated: 30 days."),
        ("A customer asks how long they have to send something back. What do I tell them?", "30 days.")]
RULES = "Two house rules. Orders over 100 always ship free. And never call round on money: we lost cents that way."
PICTURES = "For every picture: always keep the colours warm, and never put text in it."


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


def with_v5():
    """The installed gate, as if GATE_PROFILE were "stage7_v5"."""
    return mock.patch.object(gate, "select_and_build_context", V5)


def flagged(messages) -> int:
    return sum(m["content"].count("CONFLICT FLAGGED") for m in messages if m["role"] == "system")


def no_ids(messages) -> list[str]:
    return [re.sub(r"source_id=[0-9a-f]{8}", "source_id=X", m["content"]) for m in messages]


def through_gate(select, turns: list[str], prompt: str) -> tuple[list[dict], dict]:
    """What the gate sends with this selection, and what it notes about it."""
    tmp, got = Path(tempfile.mkdtemp(prefix="test_kit_offline_")), []

    def catch(messages, model="", **kw):
        got.extend(messages)
        return {"model": "none", "assistant_content": "", "assistant_thinking": "", "telemetry": {}, "raw_response": {}}

    try:
        with mock.patch.object(gate, "select_and_build_context", select or gate.select_and_build_context):
            store = kit.SQLiteBlackbox(db_path=tmp / "b.db")
            kit.replay(exchanges([(t, "Noted.") for t in turns]), store, "t", tmp / "log.jsonl")
            with mock.patch.object(gate, "send_chat", catch):
                res = gate.process_prompt(prompt, task_id="t", blackbox=store, log_file=tmp / "log.jsonl")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return got, res["gate_meta"]


def gate_prompt(turns: list[str], prompt: str, scoped: bool = True):
    messages, meta = through_gate(kit.v5.select_and_build_context if scoped else V5, turns, prompt)
    return messages, meta.get("v5")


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
        for memory, found, version in (("gate", True, contextlib.nullcontext()), ("gate", False, with_v5()), ("open", True, contextlib.nullcontext())):
            with version, self.model("Ok."):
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
        self.assertIn("| open | 3 | 4 of 4 |", out)
        self.assertIn("No model was called", out)
        self.assertEqual(len(list(kit.RUNS.rglob("*.sent.json"))), 9)
        with with_v5():
            self.assertIn("left out: 'Correction: the return window is 30 days, starting this month.'", self.kit("compare", "shop", "--turns", "all")[1])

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

        with mock.patch.object(kit, "ask", ask), mock.patch.object(kit.random, "sample", lambda items, n: items[::-1]), with_v5():
            code, out = self.kit("compare", "shop", "--memories", "gate,open", "--go", typed=["9", "1"])
        self.assertEqual(code, 0, out)
        before_the_pick = out.split("--- Reply 1 ---")[1].split("That was:")[0]
        self.assertFalse("open" in before_the_pick or "gate" in before_the_pick, before_the_pick)
        self.assertIn("That was: open", out)
        self.assertIn("| gate | 1 | 0 of 2 | 10 | 1 | 0 of 1 |", out)
        self.assertIn("| open | 1 | 2 of 2 | 10 | 1 | 1 of 1 |", out)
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


class OpenMemory(Base):
    def test_different_words_still_find_the_rule(self):
        with with_v5():
            self.assertNotIn("30 days", sent("gate", SHOP[:3], SHOP[3][0])[0])
        self.assertIn("30 days", sent("gate", SHOP[:3], SHOP[3][0])[0])
        self.assertIn("30 days", sent("open", SHOP[:3], SHOP[3][0])[0])

    def test_the_subject_makes_no_difference(self):
        turns = [(RULES, "Understood."), ("The plants need water on Mondays.", "Ok.")]
        for ask in ("In `src/pricing.py`, add the shipping rule.", "In `Core/Pricing.cs`, add the shipping rule.",
                    "Write to a customer who ordered for 150.", "What should the invoice template do?"):
            text, about = sent("open", turns, ask)
            self.assertIn(RULES, text, ask)
            self.assertEqual(about["missing"], [], ask)
        self.assertIn(PICTURES, sent("open", [(PICTURES, "Will do.")], "Draw our shop at sunset.")[0])

    def test_corrected_values_are_gone_and_the_rest_of_the_message_stays(self):
        text, _ = sent("open", SHOP[:3], SHOP[3][0])
        self.assertNotIn("14 days", text)                    # neither the old rule nor the reply that repeated it
        self.assertIn("We sell garden tools.", text)

    def test_the_first_question_gets_nothing_but_itself(self):
        messages, _ = through_gate(open_memory.select_and_build_context, [], "Hello there.")
        self.assertEqual(messages, [{"role": "user", "content": "Hello there."}])

    def test_long_replies_never_push_out_what_you_said(self):
        talk = small_talk(12)
        turns = [(SHOP[2][0], "Ok.")] + [(t, f"Part {i}: " + " ".join(small_talk(200)[i * 12:i * 12 + 12])) for i, t in enumerate(talk, 1)]
        text, about = sent("open", turns, SHOP[3][0])
        for said in [SHOP[2][0], *talk]:
            self.assertIn(said, text)
        self.assertEqual(about["missing"], [])
        self.assertIn("Part 12: ", text)
        self.assertNotIn("Part 1: ", text)

    def test_messages_that_only_look_alike_are_both_kept(self):
        for first, second in (("Add a save button to the profile page.", "Add a delete button to the profile page."),
                              ("Make the first picture warmer.", "Make the second picture warmer.")):
            text, about = sent("open", [(first, "Ok."), (second, "Ok."), (second.upper(), "Ok.")], "What is left to do?")
            self.assertIn(first, text)
            self.assertEqual(text.lower().count(second.lower()), 1)              # said twice, sent once
            self.assertEqual((about["current"], about["missing"]), (2, []))
            with with_v5():
                self.assertIn(second.upper(), sent("gate", [(first, "Ok."), (second.upper(), "Ok.")], "Anything?")[1]["missing"])
            self.assertEqual(sent("gate", [(first, "Ok."), (second.upper(), "Ok.")], "Anything?")[1]["missing"], [])

    def test_a_reply_that_repeats_a_corrected_value_is_left_out(self):
        turns = [("The budget cap is $5000 for this build.", "Understood, the budget cap is $5000 and I will plan around it."),
                 ("Correction: the budget cap is $6000 for this build.", "Ok."), ("Any news?", "The budget cap is $5000.")]
        text, _ = sent("open", turns, "Plan the purchases.")
        self.assertIn("$6000", text)
        self.assertNotIn("$5000", text)

    def test_a_long_conversation_stays_in_its_room_and_keeps_rules_and_news(self):
        for rule, ask, word in ((RULES, "Which orders ship free?", "Orders over 100 always ship free"),
                                (PICTURES, "Draw a picture of the harbour.", "never put text in it")):
            turns = [rule] + small_talk(150) + ["The newest thing is the violet door."]
            messages, meta = through_gate(open_memory.select_and_build_context, turns, ask)
            text, about = messages[0]["content"], meta["open"]
            self.assertEqual(about["mode"], "choose")
            self.assertIn(word, text)
            self.assertIn("violet door", text)
            self.assertLessEqual(meta["delivered_context_tokens_est"], open_memory.FILL_TOKENS)
            self.assertLess(about["sent"], about["current"])

    def test_a_long_conversation_adds_the_last_exchange_and_no_older_talk(self):
        talk = small_talk(150)
        turns = [(t, "Fine.") for t in talk[:-1]] + [(talk[-1], "Here is the poem about rain.")]
        text, _ = sent("open", turns, "Shorten it.")
        self.assertIn(talk[-1], text)
        self.assertIn("Here is the poem about rain.", text)
        self.assertLess(sum(t in text for t in talk), 10)

    def test_house_rules_survive_a_long_conversation_about_anything(self):
        for ask in ("What should the invoice template do?", "Describe a poster for the fair."):
            messages, meta = through_gate(open_memory.select_and_build_context, [RULES] + small_talk(150), ask)
            self.assertEqual(meta["open"]["mode"], "choose")
            self.assertIn("never call round on money", messages[0]["content"], ask)

    def test_the_installed_gate_is_left_as_it_was(self):
        before = open_memory.v4.is_coding_turn
        with mock.patch.object(open_memory.v5, "select_and_build_context", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            through_gate(open_memory.select_and_build_context, ["One."], "Two?")
        self.assertIs(open_memory.v4.is_coding_turn, before)
        self.assertIs(gate.select_and_build_context, SELECTION)


class ConflictScope(Base):
    """stage7_v5_conflict_scope: unrelated conflicts stay out, related ones still arrive whole."""
    NOISE = ["The tea in the kitchen is free for visitors.", "Our newsletter goes out on the first Tuesday.",
             "The blue van needs new tyres.", "Marta prefers morning meetings.", "The printer is on the second floor.",
             "We painted the fence last summer.", "The choir sings in the hall on Sundays.", "Lunch is soup today."]
    A = "A fragile parcel with a second stop waits 2 hours at the depot before it leaves for the next stop."
    B = "A fragile parcel with a second stop does not wait 2 hours at the depot before it leaves; it leaves for the next stop at once."
    C = "A fragile parcel with a second stop never waits 2 hours at the depot; it waits 5 hours before it leaves for the next stop."
    REQUEST = ("In `Core/ParcelRoute.cs`, add a method that returns how long a fragile parcel waits at the depot when it has a "
               "second stop, and when it leaves for the next stop. Keep the existing public methods and their names.")
    UNRELATED = ["The deployment window for the Atlas release is Saturday night.",
                 "The deployment window for the Atlas release is not Saturday night."]

    def test_a_related_conflict_arrives_with_both_sides(self):
        for _ in range(6):                  # record ids are random, so order faults only show up over repeats
            messages, meta = gate_prompt(self.NOISE[:4] + [self.A] + self.NOISE[4:] + [self.B], self.REQUEST)
            text = messages[0]["content"]
            self.assertTrue(flagged(messages) == 2 and self.A in text and self.B in text, meta)

    def test_linked_conflicts_arrive_together(self):
        messages, meta = gate_prompt([self.A] + self.NOISE + [self.B, self.C], self.REQUEST)
        self.assertEqual(flagged(messages), 3, meta)

    def test_an_unrelated_conflict_stays_out_of_a_long_request(self):
        messages, meta = gate_prompt(self.UNRELATED + self.NOISE, self.REQUEST)
        self.assertEqual((flagged(messages), len(meta["set_aside"])), (0, 2), meta)

    def test_short_questions(self):
        turns = self.UNRELATED + ["The lunch order for the team is pizza with olives on Friday.", "We also like long walks."]
        self.assertEqual(flagged(gate_prompt(turns, "When is the deployment window?")[0]), 2)
        messages, _ = gate_prompt(turns, "What did we pick for the lunch order?")
        self.assertEqual(flagged(messages), 0)
        self.assertIn("pizza", messages[0]["content"])
        money = ["The budget cap is $5000 for this build.", "The budget cap is $6000 for this build."]
        self.assertEqual(flagged(gate_prompt(money, "What is our budget?")[0]), 2)

    def test_without_conflicts_nothing_changes(self):
        turns = ["The shop opens at 8 am.", "The sign is blue.", "We must never use red paint."]
        new, old = (gate_prompt(turns, "What colour is the sign?", scoped)[0] for scoped in (True, False))
        self.assertEqual(no_ids(new), no_ids(old))


class ZLast(unittest.TestCase):
    def test_the_gate_and_its_data_are_unchanged(self):
        self.assertEqual([str(p) for p in WATCHED if kit.sha(p) != BEFORE[p]], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
