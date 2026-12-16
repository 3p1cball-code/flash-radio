# Flash Radio

**What if the next record didn't exist when you pressed Play?**

Flash Radio is a self-hosted radio station that writes and renders new songs while the current track plays. Open the player in a browser, tune in with VLC, or listen on an old ThinkPad running a text desktop. Every listener joins the same live MP3 stream.

![Flash Radio player with the live queue, OpenCode model picker and variation slider](media/player.png)

## Listen

These are short recordings, not a public stream. Click a title to play the MP3 in your browser.

| Sample | What to listen for |
|---|---|
| [Uplifting trance](https://raw.githubusercontent.com/3p1cball-code/flash-radio/main/media/trance.mp3) | An instrumental generated for the demo |
| [Krugkapitän](https://raw.githubusercontent.com/3p1cball-code/flash-radio/main/media/krugkapitaen.mp3) | A German ska track with brass and an offbeat guitar |
| [Flash News](https://raw.githubusercontent.com/3p1cball-code/flash-radio/main/media/flash-news.mp3) | The short disco station ID and German voice intro |

## How it works

1. The first listener starts production. A Linux host asks OpenCode for a title, an English sound description and structured lyrics. Only a stateless generation endpoint is used.
2. ACE Music V1 Flash renders on a GPU workstation reached over SSH. The host retrieves the FLAC master, prepares a 192 kb/s, 48 kHz MP3 stream and keeps up to two songs ahead. FFmpeg mixes the next intro over the ending of the current track.
3. When two songs are ready, the newsroom can prepare a German bulletin. Kerstin opens with Berlin local time. If a skip or delay makes the recorded minute wrong, the station plays music instead and prepares a fresh bulletin. The two hosts know they are AI voices and are allowed to joke about it. They chat about the songs that just played and the next one (from the titles and descriptions the station wrote for ACE Music), read regional, national and world news from Tagesschau, an AI story from t3n and an Open-Meteo forecast for Berlin and its surroundings, add some small talk and may trigger up to two odd sound effects. The effects are synthesised by `tools/make_sfx.py` into `hooks/sfx`. Kerstin and Thorsten are voiced by the selected speech engine. Generated summaries are not editorially verified.
4. The stream ducks the music under a reusable jingle and voice intro. Already aired articles and similar reports are filtered for 24 hours. If there's nothing new, the music continues.

The last five items are available as separate MP3 and FLAC downloads. Download favourites before they leave the list or the service restarts. The audio cache is temporary.

### Programming the station

- **Model:** choose a chat model from the connected OpenCode server for songwriting and news. DeepSeek Flash is the default. Listing a model does not guarantee that its provider supports stateless generation or that your account has access.
- **Advanced:** the language model and the news speech engine sit under *Advanced*:
  - **Piper** (default) runs on the radio host CPU.
  - **Fish S2 Pro** runs on the workstation GPU through an audio.cpp server (OpenAI-style `/v1/audio/speech`). ACE Music and Fish do not fit into 12 GB together, so the station stops ACE Music before the bulletin, lets Fish speak, restarts the Fish service to release its memory and resumes music production. With two songs in reserve this pause is not audible, but the next song starts later. Fish S2 Pro uses the Fish Audio Research License; check it before any commercial use.
  - **Pocket TTS** runs on the radio host CPU and uses built-in Kyutai voices.
- **Variation:** 0% stays close to the brief; up to 50% the selected genre stays fixed. Above 50%, the chance of a genre change rises linearly to 100%. Nearby styles give way to a broader mix. Fixed tempo, length and vocal preferences remain separate controls. Shuffle deliberately picks a different genre even at low variation.
- **Language:** English and German interface labels are local to each player. Lyrics, when requested, can be English or German; the Berlin news segment is German.
  The hosts describe the music in German and announce original song titles. Piper and Pocket TTS can use pronunciation hints for entire titles without changing the transcript. Fish reads the originals.
- **Playback:** changing the program leaves the current track playing. Previously generated tracks stay in reserve until a replacement is ready. Skip and station power are shared; playback and volume are local.

### On a text desktop

![Monocell radio window showing a spectrum, transport, model and program settings](media/monocell.png)

[Install the optional Monocell client](monocell/README.md). Its controls use the same HTTP API as the browser.

## Run your own station

Tested with Python 3.13, OpenCode 2.4.1, ACE Music CLI 0.1.2 and Piper 1.9.1 on Linux. You need Python 3.11+, FFmpeg with libmp3lame, SSH and a configured OpenCode server on the host. The audio workstation needs `nvidia-smi`, an installed and initialized `acemusic` CLI with the Flash weights, and passwordless SSH from the host. The reference GPU has 12 GB VRAM. Models, credentials and generated music libraries are not included.

**On the radio host**, install the German Piper voices for news (`PIPER_DIR`):

```sh
mkdir -p ~/.local/share/flash-news
cd ~/.local/share/flash-news
python3.12 -m venv env   # or: uv venv --python 3.12 env
env/bin/pip install piper-tts==1.9.1
env/bin/python -m piper.download_voices de_DE-kerstin-medium de_DE-thorsten-high
```

**Optional speech engines.** Fish needs an audio.cpp server with the Fish S2 Pro model as a systemd user unit on the workstation (`FISH_UNIT`, default `audiocpp-fish.service`, lazy loading) and two reference voices (`FISH_VOICES`). Pocket TTS lives in its own environment on the radio host:

```sh
uv venv --python 3.12 ~/.local/opt/pocket-tts
uv pip install --python ~/.local/opt/pocket-tts/bin/python --torch-backend=cpu pocket-tts==4.0.1 tokenizers==0.22.2
```

**On the radio host**, configure `Host workstation` in `~/.ssh/config` with the correct user and key. Check that `ssh workstation nvidia-smi` works. Use a trusted network: the station has no login, and listeners can change the program and trigger model usage. OpenCode and the ACE API should stay private.

```sh
git clone https://github.com/3p1cball-code/flash-radio.git
cd flash-radio
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
export WS_HOST=workstation.local   # replace with the real hostname
export WS_SSH=workstation
export RADIO_LISTEN=127.0.0.1     # use a LAN interface for other devices
export OPENCODE_URL=http://127.0.0.1:4095
# Set OPENCODE_PASSWORD in the service environment if required.
.venv/bin/python radio.py
```

Open [the player](http://127.0.0.1:6868/) or [the stream](http://127.0.0.1:6868/stream.mp3). The first start is silent until the first track finishes rendering. Music can run out if the workstation is slower than real time. After ten minutes without listeners, the station releases an ACE service it started itself.

| Variable | Default or purpose |
|---|---|
| `RADIO_PORT`, `RADIO_LISTEN` | `6868`, `0.0.0.0` |
| `RADIO_MODEL` | `deepseek/deepseek-flash` (provider/model) |
| `RADIO_AHEAD`, `RADIO_KEEP` | 2 queued songs, 5 recent items |
| `RADIO_CACHE` | Dedicated disposable directory; **cleared recursively** at startup and shutdown |
| `RADIO_TTS` | Default speech engine: `piper`, `fish` or `pocket` |
| `FISH_URL`, `FISH_UNIT`, `FISH_VOICES`, `FISH_VRAM_MB` | `http://127.0.0.1:8090` on the workstation, `audiocpp-fish.service`, `flash-kerstin,demo-thorsten`, `7600` |
| `PIPER_DIR` | `~/.local/share/flash-news` (contains `env/` and both voice models) |
| `POCKET_PYTHON`, `POCKET_VOICES` | `~/.local/opt/pocket-tts/bin/python`, `anna,juergen` |
| `RADIO_JINGLE` | `disco-short`, `orbit`, `disco`, `ticker` or `glow` |
| `WS_MAC`, `WS_BROADCAST` | Optional Wake-on-LAN |
| `ACE_BIN`, `ACE_REMOTE_PORT`, `ACE_LOCAL_PORT` | `~/.local/bin/acemusic`, `23765`, `23799` |
| `NEED_VRAM_MB` | `8800` free before starting ACE |

The dedicated `Flash Radio` workspace in ACE is cleared between renders. Do not store other work there. The station saves its recent news log under `~/.local/state/flash-radio/`. OpenCode sends prompts to the selected provider. The model picker exposes only names and IDs.

## Development

Run `.venv/bin/python -m unittest -v`. Inspect `GET /api/state`, `/api/genres`, `/api/models`. Post partial JSON to `/api/settings`, for example `{"genre":"Deep House","variance":65}`. `POST /api/skip` takes `{}`; `POST /api/power` takes `{"on":false}`. A sample systemd user unit is included; adjust its paths and environment before installing it.

The bundled jingles are rendered once from `hooks.py` (`uv run --with numpy --with scipy hooks.py`). Space Grotesk is served locally under the [SIL Open Font License](static/OFL.txt). The [Monocell client](monocell/LICENSE) is distributed under its own license. ACE Music, the model weights, voice models and news sources have their own terms. Weather data: [Open-Meteo](https://open-meteo.com/); reporting: [Tagesschau](https://www.tagesschau.de/).
