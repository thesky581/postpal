# Postpal

An Instagram helper for small businesses that you talk to in Telegram. It learns about the business, plans
the week's posts, writes the captions, makes the pictures from the owner's photos, and publishes a post only
after the owner presses ✅.

```
Owner (Telegram)  ->  Postpal  ->  brain (Gemini, free)  ->  reply + proposed actions
                         |                                     |
                         |  every action is checked here  <----+
                         v
                    memory (one JSON file per business) -> picture maker -> preview with ✅ ✏️ Skip
                         |
                    clock (every minute): shows tomorrow's drafts, publishes approved posts on time
```

## Safety rules (kept in code, not left to the AI)

- Only chats on the allow-list get answers; others are told their chat number and nothing else.
- Nothing is published unless the owner approved that exact version of the post. Editing a post brings it
  back for a new ✅, and old preview buttons stop working.
- The AI can't publish. It can only propose actions; malformed ones (past dates, bad times, unknown posts)
  are dropped.
- A post is marked as posted before publishing starts, so it can never go out twice. A failed publish is
  reported to the owner and never retried by itself.
- A draft the owner never saw in time is skipped, not posted.

## Try it

```powershell
python -m venv .venv
.venv\Scripts\pip install pillow
.venv\Scripts\python -m postpal.run --try --offline   # no key needed: a simple rule brain
.venv\Scripts\python -m postpal.run --try             # the real Gemini brain (needs GEMINI_API_KEY)
.venv\Scripts\python -m unittest discover -s tests -t .
```

## Run it with Telegram

1. In Telegram, message @BotFather, send `/newbot`, and copy the token it gives you.
2. Set `TG_TOKEN` to that token and `GEMINI_API_KEY` to a free key from Google AI Studio.
3. Run `python -m postpal.run --listen` and message your bot. It answers with your chat number.
4. Put that number in `ALLOWED_CHATS` and start again.

It runs in practice mode: at a post's time it says "this would go on Instagram now". Real publishing needs
`DRY_RUN=0`, an Instagram professional account with its token (`IG_TOKEN`, `IG_USER_ID`), the chat it
belongs to (`IG_CHAT`), and a public address for the pictures (`PUBLIC_BASE`).

## Limits of version 1

- Picture headlines are in English; captions can be in any language.
- One Instagram account at a time. Posting for other businesses needs Meta's app review.
- Feed pictures only, no Reels or Stories yet.
