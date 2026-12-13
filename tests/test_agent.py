import io
import json
import shutil
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta
from pathlib import Path

from PIL import Image

from postpal import pictures
from postpal.agent import Agent
from postpal.brain import BrainError, GeminiBrain, RuleBrain, parse_answer
from postpal.store import UAE, Store
from postpal.telegram import Telegram

CHAT = 42


class FakeTelegram:
    def __init__(self):
        self.sent = []   # (kind, chat, text, buttons, path)

    def send_text(self, chat, text, buttons=None):
        self.sent.append(("text", str(chat), text, buttons, None))
        return len(self.sent)

    def send_photo(self, chat, path, caption="", buttons=None):
        self.sent.append(("photo", str(chat), caption, buttons, str(path)))
        return len(self.sent)

    def download(self, file_id, out):
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (1200, 900), (180, 120, 80)).save(out)

    def remove_buttons(self, *a):
        pass

    def answer_callback(self, *a):
        pass

    def last(self, kind=None):
        return [s for s in self.sent if kind in (None, s[0])][-1]


class ScriptedBrain:
    def __init__(self, *answers):
        self.answers, self.contexts = list(answers), []

    def think(self, context):
        self.contexts.append(context)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


class Clock:
    def __init__(self, when):
        self.when = when

    def __call__(self):
        return self.when


def text(msg, chat=CHAT):
    return {"message": {"chat": {"id": chat, "type": "private"}, "text": msg}}


def press(button_data, chat=CHAT):
    return {"callback_query": {"id": "q", "data": button_data, "message": {"chat": {"id": chat}, "message_id": 9}}}


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.store = Store(self.dir)
        self.tg = FakeTelegram()
        self.clock = Clock(datetime(2026, 12, 14, 10, 0, tzinfo=UAE))   # a Monday
        self.logs = []

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def agent(self, brain, allowed=(str(CHAT),), publisher=None):
        return Agent(self.store, brain, self.tg, allowed=list(allowed), publisher=publisher,
                     now=self.clock, log=self.logs.append)

    def onboard_and_plan(self, agent):
        agent.handle(text("My business is Saffron and Bean, a coffee shop in Al Ain"))
        agent.handle(text("3 posts a week"))
        agent.handle(text("plan my week"))
        return self.store.load(CHAT)


class SafetyTests(Base):
    def test_unknown_chat_is_refused_without_using_the_ai(self):
        brain = ScriptedBrain()
        self.agent(brain).handle(text("hello", chat=7))
        self.assertIn("chat number is 7", self.tg.last()[2])
        self.assertEqual(brain.contexts, [])
        self.assertEqual(self.store.all(), [])

    def test_empty_allow_list_means_nobody(self):
        self.agent(ScriptedBrain(), allowed=()).handle(text("hi"))
        self.assertIn("private test", self.tg.last()[2])

    def test_brain_cannot_approve_a_post_the_owner_never_saw(self):
        agent = self.agent(RuleBrain())
        business = self.onboard_and_plan(agent)
        draft = [p for p in business["posts"] if p["status"] == "draft"][0]
        agent.brain = ScriptedBrain({"reply": "Approved!", "actions": [{"do": "approve", "post": draft["id"]}]})
        agent.handle(text("approve everything"))
        self.assertEqual(self.store.load(CHAT)["posts"][1]["status"], "draft")
        self.assertTrue(any("approve refused" in l for l in self.logs))

    def test_brain_cannot_approve_even_a_post_the_owner_saw(self):
        agent = self.agent(RuleBrain())
        self.onboard_and_plan(agent)                      # p1 is shown, status waiting
        agent.brain = ScriptedBrain({"reply": "Approved!", "actions": [{"do": "approve", "post": "p1"}]})
        agent.handle(text("yes"))
        self.assertEqual(self.store.load(CHAT)["posts"][0]["status"], "waiting")

    def test_nothing_is_published_without_approval(self):
        agent = self.agent(RuleBrain())
        self.onboard_and_plan(agent)
        self.clock.when += timedelta(days=10)
        agent.tick()
        business = self.store.load(CHAT)
        self.assertFalse(any(p["status"] == "posted" for p in business["posts"]))
        self.assertFalse(any("would go on Instagram" in s[2] for s in self.tg.sent))

    def test_old_preview_buttons_stop_working_after_a_change(self):
        agent = self.agent(RuleBrain())
        self.onboard_and_plan(agent)
        old_ok = self.tg.last("photo")[3][0][0][1]          # "ok:p1:1"
        agent.handle(text("headline p1: Fresh saffron latte"))
        agent.handle(press(old_ok))
        self.assertEqual(self.store.load(CHAT)["posts"][0]["status"], "waiting")
        new_ok = self.tg.last("photo")[3][0][0][1]
        self.assertEqual(new_ok, "ok:p1:2")
        agent.handle(press(new_ok))
        self.assertEqual(self.store.load(CHAT)["posts"][0]["status"], "approved")

    def test_a_failed_publish_is_reported_and_not_retried(self):
        calls = []

        def broken(business, post):
            calls.append(post["id"])
            raise RuntimeError("token expired")
        agent = self.agent(RuleBrain(), publisher=broken)
        self.onboard_and_plan(agent)
        agent.handle(press(self.tg.last("photo")[3][0][0][1]))
        self.clock.when += timedelta(days=2)
        agent.tick()
        agent.tick()
        self.assertEqual(calls, ["p1"])
        self.assertEqual(self.store.load(CHAT)["posts"][0]["status"], "failed")
        self.assertTrue(any("won't try again" in s[2] for s in self.tg.sent))


class FlowTests(Base):
    def test_onboarding_saves_the_profile(self):
        agent = self.agent(RuleBrain())
        agent.handle(text("/start"))
        agent.handle(text("My business is Saffron and Bean, a coffee shop in Al Ain"))
        agent.handle(text("3 posts a week"))
        profile = self.store.load(CHAT)["profile"]
        self.assertEqual(profile["name"], "Saffron And Bean")
        self.assertEqual(profile["what"], "coffee shop")
        self.assertEqual(profile["city"], "Al Ain")
        self.assertEqual(profile["posts_per_week"], 3)

    def test_plan_starts_tomorrow_and_shows_the_first_post(self):
        agent = self.agent(RuleBrain())
        business = self.onboard_and_plan(agent)
        self.assertEqual(len(business["posts"]), 3)
        self.assertEqual(business["posts"][0]["day"], "2026-12-15")
        kind, _, caption, buttons, path = self.tg.last("photo")
        self.assertIn("Post p1 · tomorrow at 7 pm", caption)
        self.assertEqual([b[0] for b in buttons[0]], ["✅ Post it", "✏️ Change", "Skip"])
        self.assertEqual(Image.open(path).size, (1080, 1350))
        self.assertEqual(business["posts"][0]["status"], "waiting")

    def test_approved_post_goes_out_once_at_its_time(self):
        agent = self.agent(RuleBrain())
        self.onboard_and_plan(agent)
        agent.handle(press(self.tg.last("photo")[3][0][0][1]))
        self.assertIn("tomorrow at 7 pm", self.tg.last()[2])
        self.clock.when = datetime(2026, 12, 15, 18, 59, tzinfo=UAE)
        agent.tick()
        self.assertEqual(self.store.load(CHAT)["posts"][0]["status"], "approved")
        self.clock.when = datetime(2026, 12, 15, 19, 5, tzinfo=UAE)
        agent.tick()
        agent.tick()
        practice = [s for s in self.tg.sent if "would go on Instagram" in s[2]]
        self.assertEqual(len(practice), 1)
        self.assertEqual(self.store.load(CHAT)["posts"][0]["status"], "posted")

    def test_clock_shows_drafts_a_day_ahead_and_skips_ones_never_seen(self):
        agent = self.agent(RuleBrain())
        self.onboard_and_plan(agent)          # p1 shown; p2 and p3 are drafts
        business = self.store.load(CHAT)
        p2 = business["posts"][1]
        self.clock.when = datetime.fromisoformat(p2["day"] + "T09:00:00+04:00")
        agent.tick()
        self.assertEqual(self.store.load(CHAT)["posts"][1]["status"], "waiting")
        self.clock.when += timedelta(days=30)
        agent.tick()
        p3 = self.store.load(CHAT)["posts"][2]
        self.assertEqual(p3["status"], "skipped")
        self.assertTrue(any("missed its time" in s[2] for s in self.tg.sent))

    def test_photo_is_saved_and_used_in_the_picture(self):
        agent = self.agent(RuleBrain())
        self.onboard_and_plan(agent)
        agent.handle({"message": {"chat": {"id": CHAT, "type": "private"}, "caption": "our latte",
                                  "photo": [{"file_id": "small", "width": 90, "height": 90},
                                            {"file_id": "big", "width": 1200, "height": 900}]}})
        business = self.store.load(CHAT)
        self.assertEqual(business["photos"], [{"id": "ph1", "note": "our latte"}])
        self.assertEqual(business["posts"][0]["photo"], "ph1")
        self.assertTrue(self.store.photo_path(CHAT, "ph1").exists())
        self.assertNotIn("Send me a photo", self.tg.last("photo")[2])

    def test_change_button_then_text_goes_to_that_post(self):
        brain = RuleBrain()
        agent = self.agent(brain)
        self.onboard_and_plan(agent)
        agent.handle(press(self.tg.last("photo")[3][0][1][1]))       # ✏️ Change
        agent.brain = ScriptedBrain({"reply": "Shorter now.", "actions": []})
        agent.handle(text("make it shorter"))
        self.assertEqual(agent.brain.contexts[0]["message"], "About post p1: make it shorter")

    def test_new_plan_replaces_unapproved_posts_but_keeps_approved_ones(self):
        agent = self.agent(RuleBrain())
        self.onboard_and_plan(agent)
        agent.handle(press(self.tg.last("photo")[3][0][0][1]))       # approve p1
        agent.handle(text("plan my week"))
        statuses = {p["id"]: p["status"] for p in self.store.load(CHAT)["posts"]}
        self.assertEqual(statuses["p1"], "approved")
        self.assertEqual(statuses["p2"], "skipped")
        self.assertEqual(statuses["p4"], "waiting")

    def test_bad_plan_items_are_dropped_and_text_is_cleaned(self):
        brain = ScriptedBrain({"reply": "Planned.", "actions": [{"do": "plan", "posts": [
            {"day": "2026-12-01", "time": "19:00", "headline": "Past", "caption": "x"},
            {"day": "2027-06-01", "time": "19:00", "headline": "Too far", "caption": "x"},
            {"day": "2026-12-16", "time": "7pm", "headline": "Bad time", "caption": "x"},
            {"day": "2026-12-16", "time": "20:30", "headline": "  Good   one " + "x" * 100,
             "caption": "Line one\n\n\n\nLine two", "hashtags": ["#Al Ain!", "coffee", ""]},
            {"day": "2026-12-17", "time": "20:30", "headline": "No caption"}]}]})
        self.agent(brain).handle(text("plan"))
        posts = self.store.load(CHAT)["posts"]
        self.assertEqual(len(posts), 1)
        self.assertEqual(len(posts[0]["headline"]), 70)
        self.assertTrue(posts[0]["headline"].startswith("Good one"))
        self.assertEqual(posts[0]["caption"], "Line one\n\nLine two")
        self.assertEqual(posts[0]["hashtags"], ["AlAin", "coffee"])

    def test_ai_outage_gets_a_polite_message(self):
        self.agent(ScriptedBrain(BrainError("busy"))).handle(text("hello"))
        self.assertIn("AI service is busy", self.tg.last()[2])
        self.assertEqual(self.store.load(CHAT)["history"][-1]["text"], "hello")


class BrainTests(unittest.TestCase):
    def test_parse_answer_copes_with_a_code_fence(self):
        got = parse_answer('```json\n{"reply": "Hi", "actions": [{"do": "preview", "post": "p1"}, 5]}\n```')
        self.assertEqual(got, {"reply": "Hi", "actions": [{"do": "preview", "post": "p1"}]})

    def test_gemini_tries_the_next_model_when_one_is_busy(self):
        asked = []

        def opener(req, timeout=None):
            model = req.full_url.split("/models/")[1].split(":")[0]
            asked.append(model)
            if model == "busy-model":
                raise urllib.error.HTTPError(req.full_url, 503, "busy", {}, io.BytesIO(b""))
            body = {"candidates": [{"content": {"parts": [{"text": '{"reply": "ok", "actions": []}'}]}}]}
            return io.BytesIO(json.dumps(body).encode())
        brain = GeminiBrain(key="k", opener=opener, sleep=lambda s: None, models=["busy-model", "good-model"])
        self.assertEqual(brain.think({"message": "hi"})["reply"], "ok")
        self.assertEqual(asked, ["busy-model", "busy-model", "good-model"])


class PictureTests(unittest.TestCase):
    def test_long_headline_stays_inside_the_picture(self):
        out = Path(tempfile.mkdtemp()) / "p.jpg"
        post = {"id": "p1", "headline": "Our extraordinarily long weekend celebration special announcement"}
        pictures.make(post, {"name": "A Shop", "what": "coffee"}, out)
        from PIL import ImageDraw
        draw = ImageDraw.Draw(Image.new("RGB", (1, 1)))
        fnt, lines, _ = pictures.fit_headline(draw, post["headline"], pictures.W - pictures.MARGIN * 2, 4)
        self.assertTrue(all(draw.textlength(l, font=fnt) <= pictures.W - pictures.MARGIN * 2 for l in lines))
        self.assertEqual(Image.open(out).size, (1080, 1350))

    def test_text_colour_contrasts_with_the_background(self):
        self.assertEqual(pictures.ink_on((20, 30, 60)), (255, 255, 255))
        self.assertEqual(pictures.ink_on((245, 200, 80)), (22, 22, 22))
        self.assertEqual(pictures.theme({"what": "Nail salon"})[0], pictures.hex_rgb("#6E2A49"))


class TelegramTests(unittest.TestCase):
    def test_photo_upload_carries_the_buttons(self):
        seen = {}

        def opener(req, timeout=None):
            seen["body"] = req.data
            return io.BytesIO(b'{"ok": true, "result": {"message_id": 5}}')
        path = Path(tempfile.mkdtemp()) / "x.jpg"
        Image.new("RGB", (10, 10)).save(path)
        mid = Telegram("T", opener=opener).send_photo(1, path, "hi", buttons=[[("✅ Post it", "ok:p1:1")]])
        self.assertEqual(mid, 5)
        self.assertIn(b'"callback_data": "ok:p1:1"', seen["body"])


if __name__ == "__main__":
    unittest.main()
