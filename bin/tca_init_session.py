#!/usr/bin/env python3

# One-off Telegram login to create a .session file.

from __future__ import annotations
import os
import getpass
import asyncio
from pathlib import Path
from dotenv import load_dotenv
from telethon import TelegramClient
from telethon.tl.types import User
from telethon.errors import SessionPasswordNeededError, PasswordHashInvalidError


MAX_PASSWORD_ATTEMPTS = 3

def load_envs():
    env_file = os.getenv("TCA_ENV_FILE")
    if env_file:
        load_dotenv(env_file)
        return
    
    local_env = Path(".env")
    if local_env.exists():
        load_dotenv(local_env)
        return
    
    fallback_env = Path("/etc/tca/tca.env")
    if fallback_env.exists():
        load_dotenv(fallback_env)

# A helper to get an attribute from .env as string; if none, return default
def env_str(name: str, default: str = "") -> str:
    v = os.getenv(name, default)
    if isinstance(v, str):
        return v
    return str(v or default)

async def _sign_in_with_retry(client: TelegramClient, max_attempts: int = MAX_PASSWORD_ATTEMPTS) -> None:
    for attempt in range(1, max_attempts + 1):
        pwd = getpass.getpass("Password: ")
        if not pwd:
            print(f"Password cannot be empty ({attempt}/{max_attempts}]). Please try again.")
            continue
        try:
            await client.sign_in(password=pwd)
            return
        except PasswordHashInvalidError:
            remaining = max_attempts - attempt
            if remaining > 0:
                print(f"Invalid password ({attempt}/{max_attempts}). Please try again.")
            else:
                raise SystemExit(f"Too many invalid password attempts ({max_attempts}). Aborting login. Please confirm your password and try again.")

async def main():
    load_envs()

    api_id = int(os.getenv("API_ID", "0"))
    api_hash = env_str("API_HASH")
    session_name = env_str("SESSION_NAME", "tca_session")
    session_dir = Path(env_str("SESSION_DIR", "./data/sessions"))

    if api_id == 0 or api_hash == "":
        raise SystemExit("API_ID/API_HASH missing. Set them in .env or environment variables. See README.md for instructions.")

    session_dir.mkdir(parents=True, exist_ok=True)
    session_stem = session_dir / session_name

    client = TelegramClient(str(session_stem), api_id, api_hash)
    await client.connect()

    if not await client.is_user_authorized():
        print("No authorised session — starting login flow.")
        phone = input("Phone (e.g. +447700900123): ").strip()
        await client.send_code_request(phone)
        code = input("Login code (Telegram just sent it): ").strip()
        try:
            await client.sign_in(phone=phone, code=code)
        except SessionPasswordNeededError:
            await _sign_in_with_retry(client)

    # For sanity check
    me = await client.get_me()
    if not isinstance(me, User):
        raise SystemExit("Login failed — get_me() returned None.")

    print(f"Logged in as: {me.first_name} {me.last_name or ''} (@{me.username or 'no-username'})")
    print(f"Session saved at: {session_stem}.session")
    
    res = client.disconnect()
    if res is not None:
        await res

if __name__ == "__main__":
    asyncio.run(main())