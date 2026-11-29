"""One-time interactive helper to generate TG_SESSION_STRING for GitHub Secrets."""

import os
from telethon.sync import TelegramClient
from telethon.sessions import StringSession


def main() -> None:
    api_id = os.environ.get("TG_API_ID") or input("Enter TG_API_ID: ").strip()
    api_hash = os.environ.get("TG_API_HASH") or input("Enter TG_API_HASH: ").strip()
    with TelegramClient(StringSession(), int(api_id), api_hash) as client:
        print("\n=== Copy the line below into GitHub Secret: TG_SESSION_STRING ===")
        print(client.session.save())


if __name__ == "__main__":
    main()
