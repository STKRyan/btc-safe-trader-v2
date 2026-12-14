# Jarvis isolated audio receive / local STT experiment

Branch: `test/jarvis-audio-receive-stt`  
Base: `fix/jarvis-calls-channel-lock`

## Safety boundary

This branch is a proof-of-concept only. It must not be merged or deployed without an explicit review and a successful live voice test. The production bot, trading services, databases, alert routing, and environment variables are unchanged.

## Existing service inspection

- `jarvis_voice_service.py` uses `discord.py` and connects with `self_deaf=True`; it currently sends audio but does not receive it.
- Existing outgoing announcements use a bounded queue (50 entries), duplicate suppression, and an 8-second cooldown.
- British Edge TTS default is `en-GB-RyanNeural`.
- Voice channel is fixed to `1575642619349041244`; slash command remains in `#jarvis-calls` (ID `1581837119977033810`).
- `Dockerfile.voice` installs FFmpeg and the production voice requirements from `requirements-voice.txt`.

## DAVE receive compatibility finding

Discord's current voice calls require DAVE E2EE. The current `discord.py` voice client can connect/send, but the installed `discord-ext-voice-recv` path is not included in this repository and upstream still has open receive-side DAVE work. Therefore the existing stack cannot be assumed to provide usable decoded PCM. Removing `self_deaf=True` alone is not a solution.

Do not add an unreviewed monkey-patch or install a community fork in the production bot. The DAVE receive layer must first pass a separate integration test against a real Discord voice channel. Until then, the full human-to-Jarvis audio pipeline is BLOCKED at receive/decrypt, not at transcription.

## Local transcription selection: Vosk

Vosk is the first isolated STT candidate because it can run locally with a small offline English model and a simple PCM interface. Whisper.cpp remains a comparison candidate if Vosk accuracy is insufficient. No paid API or network transcription service is used.

The new `jarvis_local_stt.py` adapter:
- Loads a pre-installed model from `JARVIS_VOSK_MODEL_PATH`; it never downloads a model.
- Accepts decoded mono, signed 16-bit little-endian PCM at 16 kHz.
- Limits each utterance to 15 seconds (480,000 bytes).
- Returns an empty string for empty audio and bounds returned text.
- Imports Vosk lazily so the production voice service has no new runtime dependency.

Optional install, only in a disposable experiment environment:

```bash
python -m pip install -r requirements-voice-stt-experiment.txt
```

Download and unpack a Vosk English model separately, then set `JARVIS_VOSK_MODEL_PATH` to that local directory. Do not commit model files.

## What is and is not proven

Automated unit tests use a fake Vosk module. They validate input bounds, empty audio, sample alignment, and text normalization without downloading a model. They do NOT measure recognition accuracy, CPU, memory, or latency. Those measurements require running the real model against a consented human speech sample on the intended host.

No Discord receive/decode, chat endpoint, TTS round-trip, or real voice-channel test is claimed as passed. The receive layer remains deliberately disconnected until DAVE support is verified. No changes are made to `jarvis_voice_service.py`, `requirements-voice.txt`, `Dockerfile.voice`, or production configuration.
