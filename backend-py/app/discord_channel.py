"""app/discord_channel.py -- Discord bot connection (discord.py gateway),
per docs/MESSENGER_INTEGRATIONS_PLAN.md. Third messenger, and the one
BOT-only exception in the plan: a personal Discord account acting as a
"self-bot" violates Discord's own ToS and risks a real account ban, so
unlike Slack/Telegram this never acts as the user -- only as a separate
bot identity, seeing only servers/DMs it was explicitly invited to.

Setup is a plain bot token (created once at discord.com/developers,
Bot tab) -- there's no better alternative the way Slack had OAuth: a
Discord BOT has no "log in as yourself" concept at all, the token IS its
only credential, same as every other Discord bot framework. Stored
DPAPI-encrypted via app/secret_store.py regardless.

MESSAGE CONTENT is a privileged gateway intent, off by default -- the bot
can't read message text at all until it's enabled both in code (below)
AND in the Developer Portal (Bot tab, "Message Content Intent" toggle).
discord_set_token's own result text reminds the user of this.
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

import discord

from app import channel_seen
from app.logging_setup import log_event
from app.secret_store import decrypt_text_from_file, encrypt_text_to_file, messenger_secrets_dir
from app.task_supervisor import supervise


def _token_path(workspace_dir: str):
    return messenger_secrets_dir(workspace_dir, "discord") / "token.bin"


def get_token(workspace_dir: str) -> str | None:
    return decrypt_text_from_file(_token_path(workspace_dir))


def has_discord_token(workspace_dir: str) -> bool:
    return get_token(workspace_dir) is not None


def set_discord_token(workspace_dir: str, token: str) -> None:
    encrypt_text_to_file(_token_path(workspace_dir), token.strip(), "Discord bot token")
    log_event("plugin:discord", "token_set")


@dataclass
class DiscordChannelStatus:
    linked: bool = False
    connected: bool = False
    own_user_id: int | None = None
    last_event_at_iso: str | None = None
    last_error: str | None = None


_status = DiscordChannelStatus()
_live_client: discord.Client | None = None


def get_discord_channel_status() -> dict[str, Any]:
    return asdict(_status)


def get_live_client() -> discord.Client | None:
    return _live_client


async def _run_client(workspace_dir: str, inject_proactive: Callable[[str], None]) -> None:
    global _live_client
    token = get_token(workspace_dir)
    assert token  # caller already checked has_discord_token

    intents = discord.Intents.default()
    intents.message_content = True  # privileged -- also needs the Developer Portal toggle, see this module's own doc comment
    client = discord.Client(intents=intents)

    async def _handle(message: discord.Message, missed: bool = False) -> None:
        """One message, live or read after a time offline."""
        if message.author == client.user:
            return
        is_dm = isinstance(message.channel, discord.DMChannel)
        mentioned = client.user is not None and client.user in message.mentions
        if not (is_dm or mentioned):
            return
        channel_seen.seen.note(SEEN_KEY, message.channel.id, message.id)
        text = (message.content or "").strip()
        if not text:
            return
        kind = "DM" if is_dm else "mention"
        _status.last_event_at_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        log_event("plugin:discord", "message_received", kind=kind, channel_id=message.channel.id, missed=missed)
        when = ""
        if missed and message.created_at:
            when = f", it arrived at {message.created_at.astimezone().strftime('%Y-%m-%d %H:%M')} while Caroline was not connected"
        inject_proactive(
            f'[New Discord {kind} from "{message.author}" (channel={message.channel.id}{when}). This is Caroline\'s own '
            "separate Discord bot account, not the user's -- replying here is Caroline's own correspondence, not "
            "something done on the user's behalf, and needs no extra permission. Reply with "
            f'discord_send_message(channel="{message.channel.id}", text=...) if it needs a response:\n{text}]'
        )

    async def _keep_alive() -> None:
        while _status.connected:
            channel_seen.seen.alive(SEEN_KEY)
            await asyncio.sleep(10.0)

    @client.event
    async def on_ready() -> None:
        _status.connected = True
        _status.own_user_id = client.user.id if client.user else None
        log_event("plugin:discord", "connected", user_id=_status.own_user_id)
        try:
            await catch_up_missed(client, _handle)
        except Exception as exc:  # noqa: BLE001 -- the live channel goes on
            log_event("plugin:discord", "catch_up_failed", error=f"{type(exc).__name__}: {exc}"[:200])
        asyncio.ensure_future(_keep_alive())

    @client.event
    async def on_message(message: discord.Message) -> None:
        await _handle(message)

    _live_client = client
    try:
        await client.start(token)
    finally:
        _status.connected = False
        _live_client = None


SEEN_KEY = "discord:self"
CATCH_UP_CHANNELS = 100
CATCH_UP_PER_CHANNEL = 50


async def catch_up_missed(client: Any, handle: Callable[..., Awaitable[None]]) -> int:
    """Reads the messages that came while the bot was not connected (2026-12-02: only live events were ever handled):
    the chats it has talked in before and every text channel of its servers, since it was last known connected. A bot
    cannot list DMs, so a DM from someone it never talked to before, sent while it was offline, stays out of reach.
    The first run only records the time."""
    since = channel_seen.seen.alive_at(SEEN_KEY)
    if since is None:
        channel_seen.seen.alive(SEEN_KEY, force=True)
        return 0
    after = datetime.fromtimestamp(since - 60, tz=timezone.utc)
    channels: dict[int, Any] = {}
    for chat in channel_seen.seen.chats(SEEN_KEY):
        try:
            channel = client.get_channel(int(chat)) or await client.fetch_channel(int(chat))
        except Exception:  # noqa: BLE001 -- gone or no longer visible
            continue
        channels.setdefault(channel.id, channel)
    for channel in getattr(client, "private_channels", []) or []:
        channels.setdefault(channel.id, channel)
    for guild in getattr(client, "guilds", []) or []:
        for channel in guild.text_channels:
            channels.setdefault(channel.id, channel)
    handled = 0
    for channel in list(channels.values())[:CATCH_UP_CHANNELS]:
        try:
            async for message in channel.history(after=after, limit=CATCH_UP_PER_CHANNEL, oldest_first=True):
                if message.id > channel_seen.seen.last(SEEN_KEY, channel.id):
                    before = channel_seen.seen.last(SEEN_KEY, channel.id)
                    await handle(message, missed=True)
                    handled += channel_seen.seen.last(SEEN_KEY, channel.id) != before
        except Exception as exc:  # noqa: BLE001 -- a channel it may not read
            log_event("plugin:discord", "catch_up_channel_skipped", channel_id=getattr(channel, "id", None), error=str(exc)[:120])
    channel_seen.seen.alive(SEEN_KEY, force=True)
    log_event("plugin:discord", "catch_up_done", handled=handled)
    return handled


def start_discord_channel(workspace_dir: str, inject_proactive: Callable[[str], None]) -> asyncio.Task[None]:
    async def _loop() -> None:
        while True:
            # DPAPI decrypt + mkdir + file reads: off the event loop thread (a slow disk froze the loop, 2026-11-10)
            linked = await asyncio.to_thread(has_discord_token, workspace_dir)
            _status.linked = linked
            if not linked:
                await asyncio.sleep(30)
                continue
            try:
                await _run_client(workspace_dir, inject_proactive)
            except Exception as exc:
                _status.connected = False
                _status.last_error = str(exc)
                log_event("plugin:discord", "connection_failed", error=str(exc))
                await asyncio.sleep(5.0)

    return supervise("discord_channel", _loop)
