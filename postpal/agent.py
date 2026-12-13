"""The agent: takes Telegram updates, asks the brain, checks its actions, and runs the clock.

Safety rules kept here, not in the brain:
- only chats on the allowed list get answers (the AI quota and the Instagram account are the owner's)
- a post is published only if the owner pressed ✅ on its latest picture and its time has come
- the brain's actions are checked one by one; anything malformed is dropped, never guessed
- a post is marked "posted" before the next one starts, and a failed publish is reported, not retried
"""
import re
from datetime import date, datetime, timedelta

from . import pictures
from .brain import BrainError
from .store import (PROFILE_FIELDS, STATUSES, UAE, clean_caption, clean_text, find_post, is_color, is_time,
                    now_uae, post_moment, remember, upcoming)

PREVIEW_AHEAD = timedelta(hours=24)   # drafts are shown to the owner a day before they go out
MAX_PLAN = 14
WELCOME = ("Hi! I'm Postpal. I plan and write your Instagram posts, make the pictures, and post them "
           "once you approve.\n\nTo start: what's your business called, what do you sell, and which city are you in?")


class Agent:
    def __init__(self, store, brain, telegram, allowed=None, publisher=None, now=now_uae, log=print):
        self.store, self.brain, self.tg = store, brain, telegram
        self.allowed = None if allowed is None else {str(c) for c in allowed}   # None = anyone (terminal tests)
        self.publisher = publisher      # None = practice mode: tell the owner instead of posting
        self.now, self.log = now, log

    # ---------- Telegram updates ----------
    def handle(self, update):
        if "callback_query" in update:
            return self._button(update["callback_query"])
        msg = update.get("message") or {}
        chat = (msg.get("chat") or {}).get("id")
        if chat is None or (msg.get("chat") or {}).get("type") != "private":
            return
        if self.allowed is not None and str(chat) not in self.allowed:
            self.tg.send_text(chat, f"This is a private test of Postpal. Your chat number is {chat}: "
                                    "send it to the person running the test to be added.")
            self.log(f"refused chat {chat}")
            return
        business = self.store.load(chat)
        if msg.get("photo"):
            return self._photo(business, msg)
        text = (msg.get("text") or "").strip()
        if not text:
            return
        if text.startswith("/start"):
            self.tg.send_text(chat, WELCOME)
            remember(business, "agent", WELCOME)
            self.store.save(business)
            return
        if text.startswith("/posts"):
            self.tg.send_text(chat, self.summary(business))
            return
        if business.get("editing"):           # the owner pressed ✏️ and is now saying what to change
            post_id, business["editing"] = business["editing"], None
            text = f"About post {post_id}: {text}"
        self.converse(business, text)

    def _photo(self, business, msg):
        chat = business["chat_id"]
        photo_id = f"ph{business['next_photo']}"
        biggest = max(msg["photo"], key=lambda p: p.get("width", 0) * p.get("height", 0))
        self.tg.download(biggest["file_id"], self.store.photo_path(chat, photo_id))
        business["next_photo"] += 1
        note = clean_text(msg.get("caption"), 200)
        business["photos"].append({"id": photo_id, "note": note})
        self.converse(business, f"[photo {photo_id}] {note}".strip())

    def _button(self, query):
        chat = ((query.get("message") or {}).get("chat") or {}).get("id")
        action, post_id = ((query.get("data") or "").split(":") + ["", ""])[:2]
        if chat is None or (self.allowed is not None and str(chat) not in self.allowed):
            return
        business = self.store.load(chat)
        post = find_post(business, post_id)
        self.tg.remove_buttons(chat, (query.get("message") or {}).get("message_id"))
        if not post or post["status"] != "waiting" or post.get("version") != _version_in(query):
            self.tg.answer_callback(query["id"], "That preview is out of date.")
            return
        if action == "ok":
            post["status"] = "approved"
            self.tg.answer_callback(query["id"], "Approved")
            when = post_moment(post)
            late = when <= self.now()
            text = (f"✅ Approved. I'll post it now." if late else
                    f"✅ Approved. It goes out {_say_when(when, self.now())}.")
            self.tg.send_text(chat, text)
            remember(business, "agent", f"{text} (post {post_id})")
        elif action == "skip":
            post["status"] = "skipped"
            self.tg.answer_callback(query["id"], "Skipped")
            self.tg.send_text(chat, "OK, I won't post that one.")
            remember(business, "agent", f"Skipped post {post_id}.")
        elif action == "edit":
            business["editing"] = post_id
            self.tg.answer_callback(query["id"])
            self.tg.send_text(chat, "What should I change? For example: \"shorter caption\" or \"say it's new\".")
        self.store.save(business)

    # ---------- talking ----------
    def context(self, business, message):
        now = self.now()
        return {
            "today": now.strftime("%Y-%m-%d (%A) %H:%M"),
            "business": business["profile"],
            "photos": business["photos"][-12:],
            "posts": [{k: p.get(k) for k in ("id", "day", "time", "idea", "headline", "caption", "hashtags",
                                             "photo", "status")} for p in upcoming(business)],
            "recent_messages": business["history"][-10:],
            "message": message,
        }

    def converse(self, business, text):
        chat = business["chat_id"]
        remember(business, "owner", text)
        getattr(self.tg, "typing", lambda c: None)(chat)   # "typing…" while the AI thinks
        try:
            answer = self.brain.think(self.context(business, text))
        except BrainError as e:
            self.log(str(e))
            self.tg.send_text(chat, "Sorry, I can't think right now (the AI service is busy). Try again in a minute.")
            self.store.save(business)
            return
        to_show, notes = self.apply(business, answer["actions"])
        reply = answer["reply"] or ("Done." if answer["actions"] else "Sorry, could you say that another way?")
        self.tg.send_text(chat, reply)
        remember(business, "agent", reply)
        for note in notes:
            self.log(f"{chat}: {note}")
        for post_id in to_show:
            self.preview(business, find_post(business, post_id))
        self.store.save(business)

    # ---------- checking and applying the brain's actions ----------
    def apply(self, business, actions):
        to_show, notes = [], []
        today = self.now().date()
        for act in actions[:20]:
            kind = act.get("do")
            try:
                if kind == "save_profile":
                    self._save_profile(business, act.get("fields") or {})
                elif kind == "plan":
                    new = self._plan(business, act.get("posts") or [], today)
                    notes.append(f"planned {len(new)} posts")
                elif kind in ("edit", "use_photo", "preview", "approve", "skip"):
                    post = self._target(business, act.get("post"))
                    if not post:
                        notes.append(f"{kind}: no such post {act.get('post')}")
                        continue
                    if kind == "edit":
                        self._edit(post, act, today)
                    elif kind == "use_photo":
                        if any(p["id"] == act.get("photo") for p in business["photos"]) and post["status"] != "posted":
                            post["photo"] = act["photo"]
                            post["status"] = "draft"
                    elif kind == "preview":
                        if post["id"] not in to_show:
                            to_show.append(post["id"])
                    elif kind == "approve":     # only the owner's ✅ button approves; never the AI
                        notes.append(f"approve refused: {post['id']} needs the owner's button")
                    elif kind == "skip" and post["status"] in ("draft", "waiting", "approved"):
                        post["status"] = "skipped"
                else:
                    notes.append(f"unknown action {kind}")
            except (ValueError, TypeError, KeyError) as e:
                notes.append(f"{kind} dropped: {e}")
        # a post edited after it was previewed must be shown again
        return [p for p in to_show if find_post(business, p)["status"] in ("draft", "waiting")], notes

    def _target(self, business, post_id):
        if post_id == "NEXT":
            return next((p for p in upcoming(business) if p["status"] == "draft"), None)
        return find_post(business, str(post_id or ""))

    def _save_profile(self, business, fields):
        profile = business["profile"]
        for key, value in fields.items():
            if key not in PROFILE_FIELDS or value in (None, ""):
                continue
            if key == "posts_per_week":
                profile[key] = max(1, min(14, int(value)))
            elif key == "post_time":
                if is_time(value):
                    profile[key] = value
            elif key in ("main_color", "accent_color"):
                if is_color(value):
                    profile[key] = value.upper()
            else:
                profile[key] = clean_text(value, PROFILE_FIELDS[key])

    def _check_day_time(self, day, time_, today):
        when = date.fromisoformat(str(day))
        if not today <= when <= today + timedelta(days=60):
            raise ValueError(f"day {day} out of range")
        if not is_time(time_):
            raise ValueError(f"bad time {time_}")
        return when.isoformat(), time_

    def _fill(self, post, item):
        if "idea" in item:
            post["idea"] = clean_text(item["idea"], 120)
        if "headline" in item:
            post["headline"] = clean_text(item["headline"], 70)
        if "caption" in item:
            post["caption"] = clean_caption(item["caption"])
        if "hashtags" in item:
            tags = item["hashtags"] if isinstance(item["hashtags"], list) else []
            post["hashtags"] = [t for t in (re.sub(r"[^\w]", "", str(t).lstrip("#")) for t in tags) if t][:8]

    def _plan(self, business, items, today):
        """A new plan replaces posts that haven't been approved yet. Approved and posted ones stay."""
        new = []
        for item in items[:MAX_PLAN]:
            try:
                day, time_ = self._check_day_time(item.get("day"), item.get("time") or
                                                  business["profile"].get("post_time") or "19:00", today)
            except (ValueError, TypeError):
                continue
            post = {"id": f"p{business['next_post'] + len(new)}", "day": day, "time": time_, "idea": "",
                    "headline": "", "caption": "", "hashtags": [], "photo": None, "status": "draft", "version": 0}
            self._fill(post, item)
            if post["headline"] and post["caption"]:
                new.append(post)
        if new:
            for p in business["posts"]:
                if p["status"] in ("draft", "waiting"):
                    p["status"] = "skipped"
            business["posts"].extend(new)
            business["next_post"] += len(new)
        return new

    def _edit(self, post, item, today):
        if post["status"] in ("posted", "skipped"):
            raise ValueError(f"{post['id']} is {post['status']}")
        if item.get("day") or item.get("time"):
            post["day"], post["time"] = self._check_day_time(item.get("day") or post["day"],
                                                             item.get("time") or post["time"], today)
        self._fill(post, {k: v for k, v in item.items() if v not in (None, "", [])})
        post["status"] = "draft"   # changed: the owner has to see it again before it can go out

    # ---------- showing a post ----------
    def preview(self, business, post):
        chat = business["chat_id"]
        post["version"] = post.get("version", 0) + 1
        photo = self.store.photo_path(chat, post["photo"]) if post.get("photo") else None
        out = self.store.picture_path(chat, post["id"], post["version"])
        pictures.make(post, business["profile"], out, photo=photo if photo and photo.exists() else None)
        when = _say_when(post_moment(post), self.now())
        tags = " ".join("#" + t for t in post.get("hashtags", []))
        caption = f"{post['caption']}\n\n{tags}".strip()
        text = f"Post {post['id']} · {when}\n\n{caption}"
        if not post.get("photo"):
            text += "\n\n(Send me a photo for this one, or I'll post this design.)"
        v = post["version"]
        self.tg.send_photo(chat, out, text, buttons=[[("✅ Post it", f"ok:{post['id']}:{v}"),
                                                      ("✏️ Change", f"edit:{post['id']}:{v}"),
                                                      ("Skip", f"skip:{post['id']}:{v}")]])
        post["status"] = "waiting"
        post["picture"] = str(out)

    # ---------- the clock ----------
    def tick(self):
        """Run every few minutes: show tomorrow's drafts, publish what's approved and due."""
        now = self.now()
        for business in self.store.all():
            if self.allowed is not None and business["chat_id"] not in self.allowed:
                continue
            changed = False
            for post in upcoming(business):
                when = post_moment(post)
                if post["status"] == "draft" and when - now <= PREVIEW_AHEAD:
                    if when < now:
                        post["status"] = "skipped"   # never shown in time; don't post it unseen
                        self.tg.send_text(business["chat_id"],
                                          f"Post {post['id']} ({post['headline']}) missed its time, so I skipped it.")
                    else:
                        self.preview(business, post)
                    changed = True
                elif post["status"] == "approved" and when <= now:
                    self._publish(business, post)
                    changed = True
            if changed:
                self.store.save(business)
        return now

    def _publish(self, business, post):
        chat = business["chat_id"]
        post["status"] = "posted"          # saved first: a crash later can never post it twice
        post["posted_at"] = self.now().isoformat(timespec="minutes")
        self.store.save(business)
        if self.publisher is None:
            self.tg.send_text(chat, f"📣 Practice mode: post {post['id']} ({post['headline']}) would go on Instagram now.")
            return
        try:
            link = self.publisher(business, post)
            post["link"] = link
            self.tg.send_text(chat, f"📣 Posted: {link or post['headline']}")
        except Exception as e:  # noqa: BLE001 - tell the owner, never retry on its own
            post["status"] = "failed"
            post["error"] = str(e)[:300]
            self.tg.send_text(chat, f"⚠️ Instagram didn't take post {post['id']}: {str(e)[:200]}\n"
                                    "I won't try again by myself. Check the page, then tell me what to do.")

    def summary(self, business):
        posts = upcoming(business)
        if not posts:
            return "No posts planned yet. Say \"plan my week\"."
        label = {"draft": "planned", "waiting": "waiting for you", "approved": "approved"}
        return "\n".join(f"{p['id']} · {_say_when(post_moment(p), self.now())} · {p['headline']} · {label[p['status']]}"
                         for p in posts)


def _version_in(query):
    parts = (query.get("data") or "").split(":")
    return int(parts[2]) if len(parts) == 3 and parts[2].isdigit() else None


def _say_when(when, now):
    days = (when.date() - now.date()).days
    clock = when.strftime("%I:%M %p").lstrip("0").replace(":00", "").lower()
    if days == 0:
        return f"today at {clock}"
    if days == 1:
        return f"tomorrow at {clock}"
    if 1 < days < 7:
        return f"{when.strftime('%A')} at {clock}"
    return f"{when.strftime('%a %d %b')} at {clock}"
