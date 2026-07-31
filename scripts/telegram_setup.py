"""Connect the Telegram digest, and prove it works.

    .quant/bin/python scripts/telegram_setup.py            # find the chat id
    .quant/bin/python scripts/telegram_setup.py --test     # send a real message

Three steps, about two minutes:

1. In Telegram, message **@BotFather**, send ``/newbot``, and answer the two
   questions. It replies with a token like ``8123456789:AAH...``.
2. Put that token in ``.env`` as ``TELEGRAM_BOT_TOKEN``. **Paste it into the
   file, never into a chat window or a terminal command** — a token in shell
   history is a token that has leaked, and anyone holding it can post as your
   bot.
3. Send your new bot any message ("hi" is fine), then run this script. Telegram
   only reveals a chat id once the chat exists, which is why the message has to
   come first.

The script then prints the chat id to put in ``TELEGRAM_CHAT_ID``, and
``--test`` sends a message so the last link in the chain is verified rather
than assumed.

Nothing here ever prints the token, and the digest itself is deliberately
sparse: an alert channel that fires every night gets muted, and a muted channel
does not carry the night that mattered.
"""

from __future__ import annotations

import argparse
import sys

import httpx

from quant.config import settings

_API = "https://api.telegram.org"
_TIMEOUT = 15.0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--test",
        action="store_true",
        help="send a message to the configured chat id, end to end",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    token = settings.telegram_bot_token
    if token is None or not token.get_secret_value():
        print(
            "\n  TELEGRAM_BOT_TOKEN is not set in .env.\n"
            "\n  Message @BotFather in Telegram, send /newbot, and paste the token"
            "\n  it gives you into .env. Paste it into the file — not into a"
            "\n  terminal command, where it would end up in your shell history.\n"
        )
        return 1
    secret = token.get_secret_value()

    identity = httpx.get(f"{_API}/bot{secret}/getMe", timeout=_TIMEOUT).json()
    if not identity.get("ok"):
        # Deliberately does not echo the response: an error body from Telegram
        # can quote the request, and the request contains the token.
        print("\n  Telegram rejected the token. Check TELEGRAM_BOT_TOKEN in .env.\n")
        return 1
    bot = identity["result"]
    print(f"\n  bot        @{bot.get('username')} ({bot.get('first_name')})")

    if args.test:
        return _send_test(secret)

    updates = httpx.get(f"{_API}/bot{secret}/getUpdates", timeout=_TIMEOUT).json()
    chats: dict[str, str] = {}
    for update in updates.get("result", []):
        message = update.get("message") or update.get("channel_post") or {}
        chat = message.get("chat") or {}
        if chat.get("id") is not None:
            name = chat.get("title") or chat.get("username") or chat.get("first_name") or "?"
            chats[str(chat["id"])] = f"{name} ({chat.get('type')})"

    if not chats:
        print(
            "\n  No chats yet. Telegram only reveals a chat id once the chat"
            "\n  exists, so open the bot above, send it any message, and run"
            "\n  this again.\n"
        )
        return 1

    print("\n  chats that have messaged this bot:")
    for chat_id, who in chats.items():
        print(f"    TELEGRAM_CHAT_ID={chat_id}    {who}")
    print(
        "\n  Put one of those in .env, then verify the whole chain with:"
        "\n    .quant/bin/python scripts/telegram_setup.py --test\n"
    )
    return 0


def _send_test(secret: str) -> int:
    chat_id = settings.telegram_chat_id
    if not chat_id:
        print("\n  TELEGRAM_CHAT_ID is not set in .env. Run this without --test first.\n")
        return 1

    response = httpx.post(
        f"{_API}/bot{secret}/sendMessage",
        json={
            "chat_id": chat_id,
            "text": (
                "✅ quant is connected.\n\n"
                "You will hear from this channel when a cycle needs attention, "
                "when the kill switch trips, and when the bar refresh fails — "
                "not every night."
            ),
        },
        timeout=_TIMEOUT,
    ).json()

    if not response.get("ok"):
        print(f"\n  Telegram refused the send: {response.get('description')}\n")
        return 1
    print(f"  chat       {chat_id}\n\n  Sent. Check your phone.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
