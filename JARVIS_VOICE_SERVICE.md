# Jarvis Discord voice service

This is a separate, persistent process. It is not launched by the five-minute GitHub Actions scanner.

## Runtime configuration

Set these secrets on the always-on host (never commit them):

- DISCORD_BOT_TOKEN: dedicated Discord bot token.
- JARVIS_VOICE_ANNOUNCEMENT_TOKEN: long random shared secret used by scanners.

Set these non-secret values:

- JARVIS_VOICE_CHANNEL_ID=1575642619349041244
- PORT=10000 (or the host-provided port)
- Optional JARVIS_TTS_VOICE=en-GB-RyanNeural (default; Edge TTS British English voice)

The bot needs the OAuth2 scopes `bot` and `applications.commands`, plus View Channel, Connect, and Speak permissions in the dedicated voice channel. Gateway intents are limited to Guilds and Guild Voice States; Message Content Intent is not required. On startup, the service registers a server-scoped `/join` command. Run `/join` in `#jarvis-calls` after joining the dedicated Jarvis voice channel. The service validates both channel IDs and refuses to join any other voice channel. FFmpeg is required for playback.

Scanner processes need JARVIS_VOICE_ANNOUNCEMENT_URL pointing to this service's reachable HTTPS base URL and the same JARVIS_VOICE_ANNOUNCEMENT_TOKEN. They also need JARVIS_CALLS_WEBHOOK_URL for the independent text destination. Set JARVIS_CALLS_WEBHOOK_URL as a GitHub Actions secret and on the existing Render scanner services; set JARVIS_VOICE_ANNOUNCEMENT_URL as a GitHub Actions variable and the scanner service environment value. Set JARVIS_VOICE_ANNOUNCEMENT_TOKEN as a GitHub Actions secret and on both scanner and voice services. DISCORD_BOT_TOKEN belongs only on the voice service.

## Slash command

- `/join` is synchronized to the guild containing the configured voice channel when the bot becomes ready.
- Invoke it in `#jarvis-calls` while you are already connected to the dedicated Jarvis voice channel.
- The bot replies privately with the connection result. The command does not move users or join a different voice channel.
- If the command is not visible, confirm the bot was invited with the `applications.commands` OAuth2 scope, then restart the voice service so it can sync the guild command.

## Event behavior

Only approved event categories are accepted. Duplicate event IDs are suppressed for 15 minutes, queue size is bounded, and speech is rate-limited. GET /health reports connection state and queue depth without exposing secrets.

## Start

Build with Dockerfile.voice on an always-on host that exposes the authenticated /announce endpoint over HTTPS (or route scanners to it over a private network). Do not use a short-lived scheduled GitHub Actions job for voice connectivity. This repository change does not create or deploy a paid host resource; the voice process will not connect until it is deployed and its secrets/permissions are configured.


## Website health integration and Render deployment

The current repository website is a Python FastAPI application at `web/app.py`; there is no `server.ts` or Node.js Express entry point in this branch. Do not import the Python Discord client into the web process. The voice bot remains a separate persistent process using `Dockerfile.voice`.

The website's existing `GET /api/v1/health` response now includes `voice_service` with `configured`, `status`, `connected`, and (when available) `queue_depth`. It probes the voice service with a two-second timeout and reports `unavailable` rather than failing the website health request if the voice service is down.

For a private Render deployment, the opt-in `render-voice.yaml` Blueprint defines a dedicated private Docker service named `jarvis-voice`. After creating it, set these values on the website and each scanner that publishes voice events:

- `JARVIS_VOICE_ANNOUNCEMENT_URL=http://jarvis-voice:10000`
- `JARVIS_VOICE_HEALTH_URL=http://jarvis-voice:10000` (website only)
- `JARVIS_VOICE_ANNOUNCEMENT_TOKEN` equal to the secret configured on the voice service.

Keep `JARVIS_CALLS_WEBHOOK_URL` configured separately on the text-alert producers. The router verifies the webhook's actual channel ID before posting to #jarvis-calls; voice announcements use only the authenticated HTTP endpoint and the fixed voice-channel ID.

**Cost and activation:** `render-voice.yaml` is configuration only. It does not create or deploy a Render resource. Its persistent `starter` private service is paid; review the current Render plan price and approve the Blueprint before applying it. No service has been deployed or charged by this repository change.
