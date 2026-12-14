# Jarvis Discord voice service

This is a separate, persistent process. It is not launched by the five-minute GitHub Actions scanner.

## Runtime configuration

Set these secrets on the always-on host (never commit them):

- DISCORD_BOT_TOKEN: dedicated Discord bot token.
- JARVIS_VOICE_ANNOUNCEMENT_TOKEN: long random shared secret used by scanners.

Set these non-secret values:

- JARVIS_VOICE_CHANNEL_ID=1575642619349041244
- PORT=10000 (or the host-provided port)
- Optional JARVIS_TTS_VOICE=en-US-GuyNeural

The bot needs View Channel, Connect, and Speak permissions in the dedicated voice channel. It does not request message-reading intents. The service validates the channel ID and refuses to start if configured for another channel. FFmpeg is required for playback.

Scanner processes need JARVIS_VOICE_ANNOUNCEMENT_URL pointing to this service's HTTPS base URL and the same JARVIS_VOICE_ANNOUNCEMENT_TOKEN. They also need JARVIS_CALLS_WEBHOOK_URL for the independent text destination.

## Event behavior

Only approved event categories are accepted. Duplicate event IDs are suppressed for 15 minutes, queue size is bounded, and speech is rate-limited. GET /health reports connection state and queue depth without exposing secrets.

## Start

Build with Dockerfile.voice on an always-on worker/container host. Do not use a short-lived scheduled GitHub Actions job for voice connectivity. The voice worker is not deployed or provisioned by this repository change.
