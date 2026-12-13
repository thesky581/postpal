"""What Postpal remembers about each business: its profile, photos, posts and the last messages.

One JSON file per Telegram chat, in data/businesses/. Files are written in full and then renamed into
place, so a run that stops halfway never leaves a broken file behind.
"""
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

UAE = timezone(timedelta(hours=4), "UAE")  # no daylight saving in the UAE

STATUSES = ("draft", "waiting", "approved", "posted", "skipped", "failed")
# draft     planned, not shown to the owner yet
# waiting   picture sent to the owner, waiting for ✅
# approved  the owner said yes; goes out at its time
# posted    published (or, in practice mode, would have been)
# skipped   the owner said no, or it was never shown in time
# failed    Instagram refused it; the owner is told and nothing is retried

PROFILE_FIELDS = {
    "name": 60, "what": 160, "city": 40, "tone": 80, "caption_language": 20,
    "posts_per_week": None, "post_time": None, "main_color": None, "accent_color": None,
}
HISTORY_KEEP = 16


def now_uae():
    return datetime.now(UAE)


def clean_text(value, limit):
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:limit].rstrip()


def clean_caption(value, limit=1800):
    """Captions keep their line breaks; everything else is squeezed."""
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in str(value or "").replace("\r", "").split("\n")]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return text[:limit].rstrip()


def is_time(value):
    return bool(re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(value or "")))


def is_color(value):
    return bool(re.fullmatch(r"#[0-9A-Fa-f]{6}", str(value or "")))


def new_business(chat_id):
    return {"chat_id": str(chat_id), "profile": {}, "photos": [], "posts": [], "history": [],
            "next_post": 1, "next_photo": 1, "editing": None}


class Store:
    def __init__(self, root):
        self.root = Path(root)

    def _file(self, chat_id):
        return self.root / "businesses" / f"{int(chat_id)}.json"

    def load(self, chat_id):
        path = self._file(chat_id)
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        return new_business(chat_id)

    def save(self, business):
        path = self._file(business["chat_id"])
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(business, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, path)

    def all(self):
        folder = self.root / "businesses"
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json"))] if folder.exists() else []

    def photo_path(self, chat_id, photo_id):
        return self.root / "photos" / str(int(chat_id)) / f"{photo_id}.jpg"

    def picture_path(self, chat_id, post_id, version):
        return self.root / "pictures" / str(int(chat_id)) / f"{post_id}-{version}.jpg"

    # small bot-wide state: where we are in Telegram's message list
    def bot_state(self):
        path = self.root / "bot.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"offset": 0}

    def save_bot_state(self, state):
        path = self.root / "bot.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state), encoding="utf-8")


def remember(business, who, text):
    business["history"].append({"who": who, "text": clean_text(text, 600)})
    business["history"] = business["history"][-HISTORY_KEEP:]


def find_post(business, post_id):
    return next((p for p in business["posts"] if p["id"] == post_id), None)


def post_moment(post):
    day = datetime.strptime(post["day"], "%Y-%m-%d")
    hour, minute = map(int, post["time"].split(":"))
    return day.replace(hour=hour, minute=minute, tzinfo=UAE)


def upcoming(business):
    """Posts not yet published or skipped, soonest first."""
    return sorted((p for p in business["posts"] if p["status"] in ("draft", "waiting", "approved")),
                  key=lambda p: (p["day"], p["time"]))
