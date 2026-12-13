"""The brain: reads the owner's message and decides what to say and what to change.

It never touches anything itself. It returns a reply and a list of actions; agent.py checks every action
before applying it. The brain cannot publish: only the owner's ✅ and the clock can.

GeminiBrain uses Google's free Gemini API. RuleBrain is a tiny offline stand-in for tests and demos.
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

MODELS = ["gemini-flash-latest", "gemini-flash-lite-latest"]   # the second is quicker but plainer
THINKING = {"gemini-flash-latest": {"thinkingLevel": "low"}}    # low: a week's plan in ~30 s, not a minute
API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

RULES = """You are Postpal, a helper that runs a small business's Instagram page. You talk with the owner
in Telegram. You plan posts, write them, show them as pictures for approval, and the system publishes the
approved ones at their time.

How you talk
- Reply in the language the owner writes in. Short and friendly: 1 to 4 sentences. Plain words, no jargon.
- Ask at most two questions in one message.
- Never say a post is published or scheduled unless the data shows its status is "approved" or "posted".

Getting to know the business (do this first if the profile is missing name or what)
- Learn: the business name, what they sell, the city, the tone they like, the caption language, how many
  posts a week, and the best time to post. Save each answer with save_profile as soon as you hear it.
- Sensible defaults if the owner doesn't care: 3 posts a week, 19:00, a warm and simple tone.

Planning
- When the owner asks for posts or a plan and you know the name and what they sell, plan the next 7 days
  with a "plan" action: posts_per_week posts on different days, starting tomorrow, at the post_time.
- Mix the kinds of post: a product, behind the scenes, a customer favourite, an offer ONLY if the owner gave
  one, a question to the followers.
- headline: the words printed on the picture. English, at most 7 words, no hashtags, no emoji.
- caption: in the caption language, 2 to 4 short lines and an easy call to action (visit, order, reply).
  At most 2 emoji.
- hashtags: 3 to 6, without the # sign, mixing the city and what they sell.
- Never invent facts: no prices, discounts, opening hours, awards or ingredients the owner didn't give.
  If a post needs one, ask, or write it without the fact.
- After planning, show the first post with "preview".

Photos
- A message like "[photo ph3] ..." means the owner sent a photo. Attach it with use_photo to the post whose
  subject matches the photo. If none matches, attach it to the next post without a photo AND edit that post
  so its idea, headline, caption and hashtags are about what is in the photo. Then preview it.

Changes and approval
- When the owner asks to change a post, use "edit", then "preview" it again. Keep the post consistent: if the
  subject changes, change the headline, caption and hashtags together so they all talk about the same thing.
- You cannot approve posts. Only the owner can, with the "✅ Post it" button under each picture. If the owner
  says yes in words, ask them to press the button.
- "skip" when the owner clearly says no to a post. If it's unclear which post, ask.

Answer with JSON only, in this shape:
{"reply": "message to the owner", "actions": [ ... ]}
Actions:
{"do": "save_profile", "fields": {"name": "", "what": "", "city": "", "tone": "", "caption_language": "",
  "posts_per_week": 3, "post_time": "19:00", "main_color": "#RRGGBB", "accent_color": "#RRGGBB"}}
  (only the fields you learned)
{"do": "plan", "posts": [{"day": "YYYY-MM-DD", "time": "HH:MM", "idea": "", "headline": "", "caption": "",
  "hashtags": [""]}]}
{"do": "edit", "post": "p2", "day": "", "time": "", "idea": "", "headline": "", "caption": "", "hashtags": []}
{"do": "use_photo", "post": "p1", "photo": "ph3"}
{"do": "preview", "post": "p1"}
{"do": "skip", "post": "p1"}
"""


class BrainError(RuntimeError):
    pass


def gemini_key():
    """GEMINI_API_KEY, or on this Windows laptop the key saved for the transcribe tool (never printed)."""
    if os.environ.get("GEMINI_API_KEY"):
        return os.environ["GEMINI_API_KEY"].strip()
    skill = Path.home() / ".claude" / "skills" / "arabic-transcribe"
    if os.name == "nt" and (skill / "gemini_transcribe.py").exists():
        sys.path.insert(0, str(skill))
        try:
            from gemini_transcribe import load_key
            return load_key()
        except SystemExit:
            pass
        finally:
            sys.path.remove(str(skill))
    raise BrainError("No Gemini key. Set GEMINI_API_KEY.")


def parse_answer(text):
    """The model is asked for JSON; this also copes with a stray ```json fence around it."""
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.S)
        if not match:
            raise BrainError("The brain did not answer in JSON") from None
        data = json.loads(match.group(0))
    if not isinstance(data, dict):
        raise BrainError("The brain's answer is not an object")
    reply = str(data.get("reply") or "").strip()
    actions = data.get("actions") or []
    if not isinstance(actions, list):
        actions = []
    return {"reply": reply, "actions": [a for a in actions if isinstance(a, dict)]}


class GeminiBrain:
    def __init__(self, key=None, opener=urllib.request.urlopen, sleep=time.sleep, models=MODELS):
        self.key, self.opener, self.sleep, self.models = key, opener, sleep, models

    def _ask(self, model, context):
        body = {
            "systemInstruction": {"parts": [{"text": RULES}]},
            "contents": [{"role": "user", "parts": [{"text": json.dumps(context, ensure_ascii=False)}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.6},
        }
        if model in THINKING:
            body["generationConfig"]["thinkingConfig"] = THINKING[model]
        req = urllib.request.Request(API.format(model=model), data=json.dumps(body).encode(), method="POST",
                                     headers={"x-goog-api-key": self.key or gemini_key(),
                                              "Content-Type": "application/json"})
        with self.opener(req, timeout=90) as reply:
            data = json.loads(reply.read())
        parts = data["candidates"][0]["content"]["parts"]
        return "".join(p.get("text", "") for p in parts if not p.get("thought"))

    def think(self, context):
        last = None
        for model in self.models:          # busy or over the free limit: try the next model
            for attempt in range(2):
                try:
                    return parse_answer(self._ask(model, context))
                except urllib.error.HTTPError as e:
                    last = f"{model}: HTTP {e.code}"
                    if e.code not in (429, 500, 503):
                        break
                    self.sleep(3 + attempt * 5)
                except (BrainError, KeyError, IndexError, json.JSONDecodeError, OSError) as e:
                    last = f"{model}: {e}"
        raise BrainError(f"The AI is not answering right now ({last})")


class RuleBrain:
    """Offline stand-in: understands a few fixed phrases. Used by the tests and the demo without a key."""

    def think(self, context):
        msg = context["message"].strip()
        low = msg.lower()
        profile, posts = context["business"], context["posts"]
        if m := re.match(r"(?:my business is|we are|i run|i own)\s+(.+?)(?:,\s*(?:a|an)\s+(.+?))?(?:\s+in\s+(.+?))?\.?$", low):
            name = msg[m.start(1):m.end(1)].strip().title()
            fields = {"name": name}
            if m.group(2):
                fields["what"] = m.group(2)
            if m.group(3):
                fields["city"] = msg[m.start(3):m.end(3)].strip().title()
            return {"reply": f"Nice to meet you, {name}! How many posts a week would you like?",
                    "actions": [{"do": "save_profile", "fields": fields}]}
        if m := re.search(r"(\d+)\s+(?:posts?|times)\s+a\s+week", low):
            return {"reply": "Got it. Say \"plan my week\" when you're ready.",
                    "actions": [{"do": "save_profile", "fields": {"posts_per_week": int(m.group(1))}}]}
        if "plan" in low:
            count = int(profile.get("posts_per_week") or 3)
            start = context["today"][:10]
            from datetime import date, timedelta
            first = date.fromisoformat(start) + timedelta(days=1)
            step = max(1, 7 // count)
            ideas = ["Our best seller", "Behind the counter", "A customer favourite", "Ask our followers",
                     "Fresh this week", "Meet the team", "Weekend plans"]
            plan = [{"day": (first + timedelta(days=i * step)).isoformat(), "time": profile.get("post_time") or "19:00",
                     "idea": ideas[i % len(ideas)], "headline": ideas[i % len(ideas)],
                     "caption": f"{ideas[i % len(ideas)]} at {profile.get('name', 'our place')}.\nCome and see us!",
                     "hashtags": ["smallbusiness", (profile.get("city") or "uae").replace(" ", "").lower()]}
                    for i in range(count)]
            return {"reply": f"Here's your week: {count} posts. Here's the first one.",
                    "actions": [{"do": "plan", "posts": plan}, {"do": "preview", "post": "NEXT"}]}
        if m := re.match(r"\[photo (ph\d+)\]", low):
            target = next((p["id"] for p in posts if not p.get("photo")), None)
            if not target:
                return {"reply": "Thanks for the photo! Plan some posts first and I'll use it.", "actions": []}
            return {"reply": f"Lovely photo. I put it on post {target}.",
                    "actions": [{"do": "use_photo", "post": target, "photo": m.group(1)},
                                {"do": "preview", "post": target}]}
        if m := re.match(r"(?:headline|title)\s+(p\d+)\s*:\s*(.+)", msg, re.I):
            return {"reply": "Changed. Here it is again.",
                    "actions": [{"do": "edit", "post": m.group(1).lower(), "headline": m.group(2)},
                                {"do": "preview", "post": m.group(1).lower()}]}
        if m := re.match(r"(?:yes|approve|ok)\s+(p\d+)", low):
            return {"reply": "Press \"✅ Post it\" under the picture to approve it.", "actions": []}
        return {"reply": "Tell me about your business, or say \"plan my week\".", "actions": []}
