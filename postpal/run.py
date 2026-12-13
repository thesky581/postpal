"""Start Postpal.

  python -m postpal.run --listen   answer at once and check the clock every minute (laptop or any server)
  python -m postpal.run --tick     one pass: read new messages, check the clock, stop (GitHub Actions)
  python -m postpal.run --try      chat with it in this terminal, no Telegram needed

Settings come from the environment:
  TG_TOKEN        the Telegram bot's token (from BotFather)
  ALLOWED_CHATS   chat numbers allowed to use it, comma-separated (empty = nobody; others get their number)
  GEMINI_API_KEY  Google's free Gemini key (on this laptop the saved transcribe key is used)
  DATA_DIR        where it keeps its memory (default: data)
  Instagram publishing (all four needed, otherwise practice mode):
  IG_TOKEN, IG_USER_ID, IG_CHAT (the one chat whose posts go to that account),
  PUBLIC_BASE (a public web address where the data folder can be read, e.g. a raw GitHub link)
"""
import argparse
import os
import sys
import time
from pathlib import Path

from .agent import Agent
from .brain import GeminiBrain, RuleBrain
from .instagram import Instagram
from .store import Store


def instagram_publisher(data_dir):
    token, user, chat, base = (os.environ.get(k) for k in ("IG_TOKEN", "IG_USER_ID", "IG_CHAT", "PUBLIC_BASE"))
    if os.environ.get("DRY_RUN", "1") != "0" or not all((token, user, chat, base)):
        return None
    ig = Instagram(token, user)

    def publish(business, post):
        if business["chat_id"] != str(chat):
            raise RuntimeError("This chat isn't linked to an Instagram account yet")
        rel = Path(post["picture"]).resolve().relative_to(Path(data_dir).resolve()).as_posix()
        caption = post["caption"] + ("\n\n" + " ".join("#" + t for t in post["hashtags"]) if post["hashtags"] else "")
        return ig.publish_feed([base.rstrip("/") + "/" + rel], caption)
    return publish


def build(telegram, brain, data_dir):
    allowed = [c.strip() for c in os.environ.get("ALLOWED_CHATS", "").split(",") if c.strip()]
    return Agent(Store(data_dir), brain, telegram, allowed=allowed,   # empty list = nobody yet
                 publisher=instagram_publisher(data_dir))


def poll(agent, store, wait):
    state = store.bot_state()
    for update in agent.tg.get_updates(state["offset"], wait=wait):
        state["offset"] = update["update_id"] + 1
        store.save_bot_state(state)       # saved first: a message that crashes the bot is never re-read
        try:
            agent.handle(update)
        except Exception as e:  # noqa: BLE001 - one bad message must not stop the bot
            agent.log(f"update {update['update_id']} failed: {e!r}")


class TerminalTelegram:
    """Prints what would go to Telegram. Pictures are saved and their path shown."""
    def __init__(self):
        self.buttons = {}

    def send_text(self, chat, text, buttons=None):
        print(f"\nPostpal: {text}")

    def send_photo(self, chat, path, caption="", buttons=None):
        print(f"\n[picture: {Path(path).resolve()}]\n{caption}")
        if buttons:
            for label, data in buttons[0]:
                self.buttons[label.split()[-1].lower().strip("✅✏️")] = data
            print("   (type: /ok, /change or /skip)")

    def download(self, file_id, out):
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_bytes(Path(file_id).read_bytes())

    def remove_buttons(self, *a):
        pass

    def answer_callback(self, *a):
        pass


def try_in_terminal(brain, data_dir):
    tg = TerminalTelegram()
    agent = Agent(Store(data_dir), brain, tg)
    chat, n = 1, 0
    print("Chat with Postpal. /photo <file> <note> sends a photo, /tick runs the clock, /posts lists posts, /quit ends.")
    agent.handle({"message": {"chat": {"id": chat, "type": "private"}, "text": "/start"}})
    while True:
        try:
            line = input("\nYou: ").strip()
        except EOFError:
            break
        n += 1
        if line in ("/quit", "/exit"):
            break
        if line == "/tick":
            agent.tick()
            continue
        if line in ("/ok", "/change", "/skip"):
            key = {"/ok": "it", "/change": "change", "/skip": "skip"}[line]
            data = tg.buttons.get(key)
            if data:
                agent.handle({"callback_query": {"id": str(n), "data": data,
                                                 "message": {"chat": {"id": chat}, "message_id": n}}})
            continue
        if line.startswith("/photo "):
            path, _, note = line[7:].partition(" ")
            agent.handle({"message": {"chat": {"id": chat, "type": "private"}, "caption": note,
                                      "photo": [{"file_id": path, "width": 1, "height": 1}]}})
            continue
        agent.handle({"message": {"chat": {"id": chat, "type": "private"}, "text": line}})


def main(argv=None):
    ap = argparse.ArgumentParser(description="Postpal: an Instagram helper you talk to in Telegram")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--listen", action="store_true")
    mode.add_argument("--tick", action="store_true")
    mode.add_argument("--try", dest="try_", action="store_true")
    ap.add_argument("--offline", action="store_true", help="use the simple rule brain instead of Gemini")
    args = ap.parse_args(argv)
    data_dir = os.environ.get("DATA_DIR", "data")
    brain = RuleBrain() if args.offline else GeminiBrain()
    if args.try_:
        return try_in_terminal(brain, data_dir)
    if not os.environ.get("TG_TOKEN"):
        sys.exit("Set TG_TOKEN to the bot's token from BotFather.")
    from .telegram import Telegram
    agent = build(Telegram(os.environ["TG_TOKEN"]), brain, data_dir)
    store = agent.store
    if args.tick:
        poll(agent, store, wait=0)
        agent.tick()
        return
    print("Postpal is listening. Press Ctrl+C to stop.")
    last_tick = 0
    while True:
        try:
            poll(agent, store, wait=25)
        except Exception as e:  # noqa: BLE001 - network hiccup: wait a little and carry on
            agent.log(f"Telegram: {e}")
            time.sleep(5)
        if time.time() - last_tick >= 60:
            agent.tick()
            last_tick = time.time()


if __name__ == "__main__":
    main()
