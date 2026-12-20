# Build it yourself

## Prerequisites

- Raspberry Pi Zero 2 W (or any Pi with GPIO)
- MAX98357A I2S amplifier connected to a speaker
- [PicoClaw](https://github.com/sipeed/picoclaw) installed
- ElevenLabs API key ([elevenlabs.io](https://elevenlabs.io))

## Install

```bash
git clone https://github.com/manaporkun/talking-flower.git
cd talking-flower
chmod +x scripts/*.sh
./scripts/setup.sh
```

## Configure

`./scripts/setup.sh` creates `voice-assistant/.env` from `.env.example` (without overwriting an existing `.env`). Edit it with your API keys and voice ID:

```bash
nano voice-assistant/.env
```

## Set up the character

```bash
cp character/SOUL.md ~/.picoclaw/workspace/
cp character/IDENTITY.md ~/.picoclaw/workspace/
cp character/AGENTS.md ~/.picoclaw/workspace/
cp character/USER.md.example ~/.picoclaw/workspace/USER.md
nano ~/.picoclaw/workspace/USER.md
```

## Audio setup

Before first playback on a Raspberry Pi Zero 2 W with a MAX98357A I2S amplifier, configure ALSA so audio doesn't clip, crackle, or pop:

- **ALSA `softvol` + mono `dmix` (`~/.asoundrc`):** The Pi Zero 2 W over-amplifies I2S output and the toy speaker is mono. A `softvol` layer over mono `dmix` tames distortion and lets multiple streams share the amplifier.
- **Background silence streamer:** Running `aplay -D speaker -f S16_LE -r 48000 -c 1 /dev/zero` in the background keeps the I2S clock active so the MAX98357A never powers down between phrases (preventing power-on/off pops).

Follow the full `~/.asoundrc` configuration and silence streamer instructions in [Hardware Guide — ALSA Configuration](hardware.md#alsa-configuration-asoundrc).

## Run

`./scripts/start.sh` starts the PicoClaw gateway automatically if it isn't already running, then launches the voice assistant:

```bash
./scripts/start.sh
```

## Run on boot

`./scripts/setup.sh` installs the systemd unit templates for your current Linux user. To install or update them at any time and enable boot startup:

```bash
./scripts/install-services.sh
sudo systemctl enable picoclaw-gateway talking-flower
sudo systemctl start picoclaw-gateway talking-flower
```

## Deploying changes

```bash
# On the Pi
cd ~/talking-flower
bash deploy.sh
```

Pulls latest from git and syncs character files to PicoClaw's workspace. Character changes take effect immediately. If `voice_assistant.py` changed, restart the service: `sudo systemctl restart talking-flower`.

## Customizing the character

Personality lives in four Markdown files in PicoClaw's workspace:

| File | Purpose |
|------|---------|
| `SOUL.md` | Personality, voice rules, audio tags |
| `IDENTITY.md` | Name, description, purpose |
| `AGENTS.md` | Direct behavioral instructions |
| `USER.md` | Info about the user |

Edit these to make any character — a pirate, a robot, a grumpy cat. The ElevenLabs v3 audio tags work with any voice.

## Configuration

All config in `voice-assistant/.env`:

| Variable | Default | Description |
|----------|---------|-------------|
| `STT_PROVIDER` | `elevenlabs` | `elevenlabs` or `openai` |
| `ELEVENLABS_MODEL_ID` | `eleven_v3` | TTS model |
| `PICOCLAW_MODEL` | `kimi-turbo` | LLM model |
| `INPUT_MODE` | `auto` | `gpio`, `keyboard`, or `auto` |
| `GPIO_BUTTON_PIN` | `17` | GPIO pin for the button |
| `SILENCE_DURATION` | `1.5` | Seconds of silence before auto-stop |
| `IDLE_CHATTER` | `1` | Enable random idle comments |
| `STARTUP_MESSAGE` | | What Flowey says on boot |

See `.env.example` for the full list.
