"""Persistent Jarvis Discord voice broadcaster; never joins any other channel."""
from __future__ import annotations
import asyncio, hashlib, os, re, tempfile, time
from collections import OrderedDict
from aiohttp import web
import discord
from discord import app_commands
import edge_tts

VOICE_CHANNEL_ID = int(os.getenv("JARVIS_VOICE_CHANNEL_ID", "1575642619349041244"))
BOT_TOKEN = os.getenv("DISCORD_BOT_TOKEN", "").strip()
INGEST_TOKEN = os.getenv("JARVIS_VOICE_ANNOUNCEMENT_TOKEN", "").strip()
HOST = os.getenv("VOICE_HTTP_HOST", "0.0.0.0")
PORT = int(os.getenv("PORT", os.getenv("VOICE_HTTP_PORT", "10000")))
VOICE_NAME = os.getenv("JARVIS_TTS_VOICE", "en-GB-RyanNeural")
MAX_QUEUE = 50
COOLDOWN_SECONDS = 8
ALLOWED_CATEGORIES = {"NEW_CALL", "CONFIRMED_FLIP", "TAKE_PROFIT", "STOP_LOSS_PROTECTION", "WHALE_EVENT", "MARKET_CHANGE"}

if not BOT_TOKEN:
    raise SystemExit("DISCORD_BOT_TOKEN is required; voice service will not start.")
if not INGEST_TOKEN:
    raise SystemExit("JARVIS_VOICE_ANNOUNCEMENT_TOKEN is required; voice service will not start.")
if VOICE_CHANNEL_ID != 1575642619349041244:
    raise SystemExit("Configured voice channel ID is not the approved Jarvis voice channel.")

# Slash commands use the interaction gateway; message-content access is not needed.
# Voice connections remain locked to VOICE_CHANNEL_ID in _target_channel().
intents = discord.Intents.none()
intents.guilds = True
intents.voice_states = True
bot = discord.Client(intents=intents)
tree = app_commands.CommandTree(bot)

COMMAND_TEXT_CHANNEL_ID = 1581837119977033810
announce_queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=MAX_QUEUE)
recent: OrderedDict[str, float] = OrderedDict()
last_spoken_at = 0.0
voice_lock = asyncio.Lock()

def _safe_text(value: str) -> str:
    value = re.sub("https?://[^ ]+", "", str(value))
    value = "".join(ch if ch.isalnum() or ch.isspace() or ch in ".,!?$%:+-" else " " for ch in value)
    return " ".join(value.split())[:500]

async def _target_channel():
    channel = bot.get_channel(VOICE_CHANNEL_ID)
    if channel is None:
        channel = await bot.fetch_channel(VOICE_CHANNEL_ID)
    if not isinstance(channel, discord.VoiceChannel) or channel.id != VOICE_CHANNEL_ID:
        raise RuntimeError("Configured destination is not the approved voice channel.")
    return channel

async def _ensure_voice_connection():
    async with voice_lock:
        channel = await _target_channel()
        guild = channel.guild
        me = guild.me
        if me is None:
            me = await guild.fetch_member(bot.user.id)
        perms = channel.permissions_for(me)
        if not perms.view_channel or not perms.connect or not perms.speak:
            raise RuntimeError("Bot requires View Channel, Connect, and Speak permissions in the dedicated voice channel.")
        client = discord.utils.get(bot.voice_clients, guild=guild)
        if client and client.is_connected():
            if client.channel.id != VOICE_CHANNEL_ID:
                await client.disconnect(force=True)
                client = None
            else:
                return client
        if client:
            try:
                await client.disconnect(force=True)
            except Exception:
                pass
        return await channel.connect(reconnect=True, timeout=20, self_deaf=True)

async def _voice_guard():
    await bot.wait_until_ready()
    while not bot.is_closed():
        try:
            await _ensure_voice_connection()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"Jarvis voice connection unavailable: {type(exc).__name__}. Retrying.")
        await asyncio.sleep(8)

async def _speak_worker():
    global last_spoken_at
    await bot.wait_until_ready()
    while not bot.is_closed():
        item = await announce_queue.get()
        try:
            wait = COOLDOWN_SECONDS - (time.monotonic() - last_spoken_at)
            if wait > 0:
                await asyncio.sleep(wait)
            client = await _ensure_voice_connection()
            if client.is_playing():
                await asyncio.sleep(2)
            if client.is_playing():
                continue
            text = _safe_text(item["text"])
            if not text:
                continue
            with tempfile.NamedTemporaryFile(prefix="jarvis-voice-", suffix=".mp3", delete=False) as tmp:
                audio_path = tmp.name
            try:
                await edge_tts.Communicate(text, VOICE_NAME).save(audio_path)
                client = await _ensure_voice_connection()
                if client.is_playing():
                    continue
                finished = asyncio.Event()
                playback_loop = asyncio.get_running_loop()
                def after_play(error):
                    if error:
                        print("Jarvis voice playback ended with an audio error.")
                    playback_loop.call_soon_threadsafe(finished.set)
                client.play(discord.FFmpegPCMAudio(audio_path), after=after_play)
                last_spoken_at = time.monotonic()
                await finished.wait()
            finally:
                try:
                    os.unlink(audio_path)
                except OSError:
                    pass
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"Jarvis voice announcement failed: {type(exc).__name__}.")
        finally:
            announce_queue.task_done()

async def announce(request: web.Request):
    if request.headers.get("Authorization", "") != "Bearer " + INGEST_TOKEN:
        raise web.HTTPUnauthorized()
    try:
        payload = await request.json()
    except Exception:
        raise web.HTTPBadRequest(text="Invalid JSON")
    if str(payload.get("voice_channel_id", "")) != str(VOICE_CHANNEL_ID):
        raise web.HTTPForbidden(text="Voice destination is locked.")
    category = str(payload.get("category", "")).upper()
    text = _safe_text(payload.get("text", ""))
    if category not in ALLOWED_CATEGORIES or not text:
        raise web.HTTPBadRequest(text="Unsupported event.")
    event_id = str(payload.get("event_id", "")).strip()
    fingerprint = event_id or hashlib.sha256((category + "|" + text).encode()).hexdigest()
    now = time.monotonic()
    for key, stamp in list(recent.items()):
        if now - stamp > 900:
            recent.pop(key, None)
    if fingerprint in recent:
        return web.json_response({"accepted": True, "duplicate": True})
    if announce_queue.full():
        raise web.HTTPServiceUnavailable(text="Voice announcement queue is full.")
    recent[fingerprint] = now
    while len(recent) > 500:
        recent.popitem(last=False)
    await announce_queue.put({"category": category, "text": text})
    return web.json_response({"accepted": True, "queued": True})

async def health(_request):
    return web.json_response({"status": "ok", "voice_channel_id": str(VOICE_CHANNEL_ID),
                              "connected": any(vc.is_connected() and vc.channel.id == VOICE_CHANNEL_ID for vc in bot.voice_clients),
                              "queue_depth": announce_queue.qsize()})

async def start_http():
    app = web.Application(client_max_size=16 * 1024)
    app.router.add_post("/announce", announce)
    app.router.add_get("/health", health)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, HOST, PORT)
    await site.start()
    print(f"Jarvis voice event endpoint listening on port {PORT}; credentials are not logged.")



async def _join_command(interaction: discord.Interaction):
    # Keep the control surface in #jarvis-calls, separate from the voice destination.
    if interaction.guild is None or interaction.channel_id != COMMAND_TEXT_CHANNEL_ID:
        await interaction.response.send_message(
            "Run /join in #jarvis-calls.", ephemeral=True
        )
        return

    caller_voice = getattr(interaction.user, "voice", None)
    caller_channel = getattr(caller_voice, "channel", None)
    if caller_channel is None or caller_channel.id != VOICE_CHANNEL_ID:
        await interaction.response.send_message(
            "Join the dedicated Jarvis voice channel first, then run /join in #jarvis-calls.",
            ephemeral=True,
        )
        return

    try:
        await _ensure_voice_connection()
        await interaction.response.send_message(
            f"Jarvis connected to <#{VOICE_CHANNEL_ID}> and is ready for market narration.",
            ephemeral=True,
        )
    except Exception as exc:
        print(f"Jarvis /join command failed: {type(exc).__name__}.")
        await interaction.response.send_message(
            "Jarvis could not connect. Check the bot's View Channel, Connect, and Speak permissions.",
            ephemeral=True,
        )


async def _sync_guild_join_command():
    channel = await _target_channel()
    guild_ref = discord.Object(id=channel.guild.id)
    command = app_commands.Command(
        name="join",
        description="Connect Jarvis to its dedicated voice channel",
        callback=_join_command,
    )
    tree.add_command(command, guild=guild_ref, override=True)
    synced = await tree.sync(guild=guild_ref)
    if not any(item.name == "join" for item in synced):
        raise RuntimeError("Discord did not register the /join command in the Jarvis server.")
    print("Jarvis /join slash command synchronized to its Discord server.")


@bot.event
async def on_ready():
    print(f"Jarvis voice service authenticated as {bot.user}; target channel is locked.")
    if not getattr(bot, "_jarvis_slash_synced", False):
        try:
            await _sync_guild_join_command()
            bot._jarvis_slash_synced = True
        except Exception as exc:
            print(f"Jarvis slash-command sync failed: {type(exc).__name__}.")
    if not getattr(bot, "_jarvis_workers_started", False):
        bot._jarvis_workers_started = True
        bot.loop.create_task(start_http())
        bot.loop.create_task(_voice_guard())
        bot.loop.create_task(_speak_worker())

bot.run(BOT_TOKEN, log_handler=None)
