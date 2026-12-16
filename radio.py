#!/usr/bin/env python3
"""Flash Radio: a shared live MP3 station backed by ACE Music V1 Flash."""

import asyncio
import base64
import contextlib
import json
import logging
import os
import pwd
import random
import re
import shutil
import socket
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

import aiohttp
from aiohttp import web
import news

HERE = Path(__file__).resolve().parent
HOME = Path(pwd.getpwuid(os.getuid()).pw_dir)


def env(name, default):
    return os.getenv(name, default)


PORT = int(env("RADIO_PORT", "6868"))
LISTEN = env("RADIO_LISTEN", "0.0.0.0")
CACHE = Path(env("RADIO_CACHE", str(HOME / ".cache/flash-radio")))
KEEP = int(env("RADIO_KEEP", "5"))  # Lieder in der Playlist (inkl. dem laufenden)
IDLE_OFF = int(env("RADIO_IDLE_OFF", "600"))  # Sekunden ohne Hörer, bis der Sender ausgeht
MAX_AUTO_LEN = int(env("RADIO_MAX_LEN", "300"))  # Obergrenze, wenn die Länge "Auto" ist
# fertige Lieder auf Vorrat: mit 1 entsteht ein Lied nur während das vorige läuft, und auf ein
# kurzes Lied kann nach einem langen eine Lücke folgen (ACE schafft hier ~2x Echtzeit)
AHEAD = int(env("RADIO_AHEAD", "2"))
WORKSPACE = "Flash Radio"  # ACE-Bibliotheks-Workspace für alle Radio-Lieder

WS_HOST = env("WS_HOST", "localhost")
WS_SSH = env("WS_SSH", "workstation")
WS_MAC = env("WS_MAC", "")
WS_BROADCAST = env("WS_BROADCAST", "255.255.255.255")
WS_BOOT_WAIT = int(env("WS_BOOT_WAIT", "300"))
ACE_BIN = env("ACE_BIN", "~/.local/bin/acemusic")
ACE_REMOTE_PORT = int(env("ACE_REMOTE_PORT", "23765"))
ACE_LOCAL_PORT = int(env("ACE_LOCAL_PORT", "23799"))
NEED_VRAM_MB = int(env("NEED_VRAM_MB", "8800"))

OC_URL = env("OPENCODE_URL", "http://127.0.0.1:4095")
OC_PASSWORD = env("OPENCODE_PASSWORD", "")
DEFAULT_MODEL = env("RADIO_MODEL", "deepseek/deepseek-flash")
DEFAULT_TTS = env("RADIO_TTS", "piper")
FISH_UNIT = env("FISH_UNIT", "audiocpp-fish.service")  # user unit on the workstation, loads lazily
FISH_VRAM_MB = int(env("FISH_VRAM_MB", "7600"))

SSH = [
    "ssh", "-F", str(HOME / ".ssh/config"),
    "-o", f"Hostname={WS_HOST}", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
]  # fmt: skip

# MP3-Strom: 192 kbit/s bei 48 kHz ergibt genau 576 Byte je Frame (1152 Samples, nie Padding),
# Dateien sind damit Frame-genau schneid- und aneinanderreihbar.
BITRATE = 192
FRAME = 576
FRAME_S = 1152 / 48000
CHUNK_FRAMES = 20
CHUNK = FRAME * CHUNK_FRAMES  # 11520 Byte
CHUNK_S = FRAME_S * CHUNK_FRAMES  # 0,48 s
NEWS_FADE = 13.5
BYTES_PER_S = BITRATE * 1000 // 8
BURST = 5  # Chunks, die ein neuer Hörer sofort bekommt (~2,4 s Puffer)
METAINT = 16000

log = logging.getLogger("radio")


# --------------------------------------------------------------------------- Hilfen


async def run(*args, timeout=60, stdin=None, binary=False):
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(stdin), timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        raise
    return proc.returncode, out if binary else out.decode(errors="replace"), err.decode(errors="replace")


async def ssh(cmd, timeout=60):
    return await run(*SSH, WS_SSH, cmd, timeout=timeout)


def last_line(text):
    lines = [x for x in text.strip().splitlines() if x.strip()]
    return lines[-1][:300] if lines else ""


def slug(text):
    text = re.sub(r"[^\w\- äöüÄÖÜß]+", "", text).strip()
    return re.sub(r"\s+", " ", text)[:80] or "Flash Radio"


class Busy(RuntimeError):
    """Die Workstation kann gerade nicht (GPU belegt, schläft, ...); später erneut versuchen."""


# --------------------------------------------------------------------------- Workstation & ACE


class Workstation:
    def __init__(self):
        self.state = "unbekannt"

    async def reachable(self):
        try:
            _, w = await asyncio.wait_for(asyncio.open_connection(WS_HOST, 22), 3)
            w.close()
            self.state = "wach"
            return True
        except (OSError, asyncio.TimeoutError):
            self.state = "nicht erreichbar"
            return False

    def magic(self):
        if not WS_MAC:
            return
        mac = bytes.fromhex(WS_MAC.replace(":", "").replace("-", ""))
        packet = b"\xff" * 6 + mac * 16
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            for target in (WS_BROADCAST, "255.255.255.255"):
                with contextlib.suppress(OSError):
                    s.sendto(packet, (target, 9))

    async def wake(self, report):
        if await self.reachable():
            return
        t0 = time.time()
        while time.time() - t0 < WS_BOOT_WAIT:
            if int(time.time() - t0) % 30 < 5:
                self.magic()
            self.state = "wird geweckt"
            report(f"Workstation wird geweckt (Wake-on-LAN, {int(time.time() - t0)} s) …")
            await asyncio.sleep(5)
            if await self.reachable():
                report("Workstation ist wach, warte kurz auf den Desktop …")
                await asyncio.sleep(20)  # SSH ist da, der Benutzerdienst-Manager evtl. noch nicht
                return
        raise Busy(f"Workstation antwortet nach {WS_BOOT_WAIT} s nicht auf Wake-on-LAN.")


class Ace:
    """ACE Music auf der Workstation, erreichbar über einen SSH-Tunnel."""

    def __init__(self, ws: Workstation):
        self.ws = ws
        self.direct = os.getenv("ACE_DIRECT", "")  # Test: ACE-API direkt, ohne Wecken/Tunnel/Start
        self.base = self.direct or f"http://127.0.0.1:{ACE_LOCAL_PORT}"
        self.tunnel = None
        self.started_by_us = False
        self.released = False  # we just freed the GPU ourselves (Fish swap): skip the second look
        self.http: aiohttp.ClientSession | None = None

    async def open(self):
        self.http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60))

    async def close(self):
        await self.stop_tunnel()
        if self.http:
            await self.http.close()

    async def ensure_tunnel(self):
        if self.direct or (self.tunnel and self.tunnel.returncode is None):
            return
        self.tunnel = await asyncio.create_subprocess_exec(
            *SSH, "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=2", "-N",
            "-L", f"127.0.0.1:{ACE_LOCAL_PORT}:127.0.0.1:{ACE_REMOTE_PORT}", WS_SSH,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )  # fmt: skip
        for _ in range(50):
            await asyncio.sleep(0.2)
            if self.tunnel.returncode is not None:
                err = (await self.tunnel.stderr.read()).decode(errors="replace")
                raise Busy("SSH-Tunnel zur Workstation: " + (last_line(err) or "beendet"))
            with contextlib.suppress(OSError):
                _, w = await asyncio.open_connection("127.0.0.1", ACE_LOCAL_PORT)
                w.close()
                return
        raise Busy("SSH-Tunnel zur Workstation kommt nicht hoch.")

    async def stop_tunnel(self):
        if self.tunnel and self.tunnel.returncode is None:
            self.tunnel.terminate()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.tunnel.wait(), 5)
        self.tunnel = None

    async def get(self, path, timeout=30):
        async with self.http.get(self.base + path, timeout=aiohttp.ClientTimeout(total=timeout)) as r:
            data = await r.json(content_type=None)
            if r.status >= 400:
                raise RuntimeError(f"ACE {r.status}: {data.get('error', data)}")
            return data

    async def post(self, path, body=None, timeout=30):
        async with self.http.post(
            self.base + path, json=body or {}, timeout=aiohttp.ClientTimeout(total=timeout)
        ) as r:
            data = await r.json(content_type=None)
            if r.status >= 400:
                raise RuntimeError(f"ACE {r.status}: {data.get('error', data) if isinstance(data, dict) else data}")
            return data

    async def download(self, path, target: Path):
        async with self.http.get(self.base + path, timeout=aiohttp.ClientTimeout(total=300)) as r:
            if r.status >= 400:
                raise RuntimeError(f"ACE {r.status} beim Download")
            with open(target, "wb") as f:
                async for block in r.content.iter_chunked(1 << 16):
                    f.write(block)

    async def info(self):
        try:
            return await self.get("/api/info", timeout=8)
        except (aiohttp.ClientError, asyncio.TimeoutError, RuntimeError, ValueError):
            return None

    async def gpu(self):
        """Freier Grafikspeicher in MB und wer ihn belegt."""
        q = (
            "nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader,nounits; "
            "nvidia-smi --query-compute-apps=pid,used_memory --format=csv,noheader,nounits | "
            'while IFS=", " read -r pid mem; do '
            'echo "$mem $(basename "$(ps -o args= -p $pid | cut -d" " -f2 | grep . || ps -o comm= -p $pid)")"; done'
        )
        rc, out, _ = await ssh(q, timeout=20)
        lines = out.strip().splitlines()
        used, total = (int(x) for x in lines[0].split(","))
        apps = []
        for line in lines[1:]:
            mem, _, name = line.partition(" ")
            if mem.isdigit() and int(mem) > 300:
                apps.append((int(mem), name))
        apps.sort(reverse=True)
        return total - used, ", ".join(f"{n} {m / 1024:.1f} GB" for m, n in apps[:4])

    async def ensure_ready(self, report):
        if self.direct:
            info = await self.info()
            if not info or info.get("readiness") != "ready":
                raise Busy(f"ACE unter {self.direct} nicht bereit")
            return
        await self.ws.wake(report)
        await self.ensure_tunnel()
        info = await self.info()
        if info and info.get("readiness") == "failed":
            report("ACE Music hängt im Fehlerzustand, starte neu …")
            await self.shutdown(force=True)
            await self.ensure_tunnel()
            info = None
        if info is None:
            free, hogs = await self.gpu()
            if free >= NEED_VRAM_MB and not self.released:
                # zweiter Blick: Skripte mit mehreren GPU-Läufen (z. B. VSR-Clips) geben den Speicher
                # zwischen zwei Läufen nur für Sekunden frei
                report("Grafikkarte scheint frei, prüfe in 15 s noch einmal …")
                await asyncio.sleep(15)
                free, hogs = await self.gpu()
            self.released = False
            if free < NEED_VRAM_MB:
                raise Busy(
                    f"Grafikkarte der Workstation belegt: {free / 1024:.1f} GB frei, ACE Music braucht "
                    f"{NEED_VRAM_MB / 1024:.1f} GB." + (f" Belegt: {hogs}." if hogs else "") + " Ich versuche es weiter."
                )
            report("Starte ACE Music auf der Workstation und lade die Modelle (1–4 min) …")
            self.started_by_us = True
            rc, out, err = await ssh(f"{ACE_BIN} service start --port {ACE_REMOTE_PORT} -q", timeout=900)
            if rc:
                raise RuntimeError("acemusic service start: " + (last_line(err) or last_line(out) or f"Exit {rc}"))
            await self.stop_tunnel()  # der alte Tunnel hat evtl. ins Leere gezeigt
            await self.ensure_tunnel()
            info = await self.info()
        t0 = time.time()
        while not info or info.get("readiness") != "ready":
            if info and info.get("readiness") == "failed":
                detail = ""
                with contextlib.suppress(Exception):
                    st = await self.get("/api/startup")
                    detail = "; ".join(m.get("error", "")[:200] for m in st.get("models", []) if m.get("error"))
                await self.shutdown(force=True)
                raise RuntimeError("ACE Music konnte die Modelle nicht laden" + (f": {detail}" if detail else "."))
            if time.time() - t0 > 900:
                raise RuntimeError("ACE Music wird nicht fertig (15 min).")
            report("ACE Music lädt die Modelle …")
            await asyncio.sleep(3)
            info = await self.info()

    async def shutdown(self, force=False):
        if self.direct:
            return
        with contextlib.suppress(Exception):
            await self.ensure_tunnel()
            if await self.info():
                await asyncio.wait_for(self.purge(tries=10), 25)
        if self.started_by_us or force:
            with contextlib.suppress(Exception):
                await self.ensure_tunnel()
                await self.post("/api/shutdown", timeout=10)
                log.info("ACE Music beendet (Grafikspeicher frei)")
            for _ in range(30):  # bis der Port wirklich zu ist
                if await self.info() is None:
                    break
                await asyncio.sleep(1)
            self.started_by_us = False
        await self.stop_tunnel()

    async def forget(self, ace_id, tries=15):
        """Lied aus der Bibliothek von ACE Music löschen (bei uns liegt die Kopie).

        Gelöscht werden kann erst, wenn ACE das Lied wirklich beendet hat; direkt nach
        `stop` antwortet es mit "Wait until the song has finished"."""
        with contextlib.suppress(Exception):
            info = await self.get(f"/api/sessions/{ace_id}", timeout=10)
            if info.get("status") in ("created", "queued", "running", "pausing"):
                await self.post(f"/api/sessions/{ace_id}/stop", timeout=10)
        for _ in range(tries):
            try:
                await self.post("/api/library", {"action": "delete_song", "id": ace_id}, timeout=10)
                return True
            except Exception:  # noqa: BLE001 - läuft evtl. noch, kurz warten
                await asyncio.sleep(1)
        log.warning("ACE-Lied %s ließ sich nicht löschen", ace_id)
        return False

    async def workspace(self):
        """Eigener Workspace in der ACE-Bibliothek, damit Reste sicher auffindbar sind."""
        lib = await self.get("/api/library")
        for w in lib.get("workspaces", []):
            if w.get("name") == WORKSPACE:
                return w["id"]
        lib = await self.post("/api/library", {"action": "create_workspace", "name": WORKSPACE})
        return next(w["id"] for w in lib["workspaces"] if w.get("name") == WORKSPACE)

    async def purge(self, tries=15):
        """Alles im Radio-Workspace löschen (Reste abgebrochener Lieder, Abstürze, Neustarts)."""
        wid = await self.workspace()
        page = await self.get(f"/api/sessions?workspace={quote(wid)}")
        ids = [s["id"] for s in page.get("sessions", [])]
        for sid in ids:
            await self.forget(sid, tries)
        if ids:
            log.info("ACE-Bibliothek aufgeräumt: %d Lied(er)", len(ids))
        return wid


# --------------------------------------------------------------------------- Songtexte


class Writer:
    """Stateless songwriting and newsroom requests through OpenCode."""

    def __init__(self):
        self.catalog = {}
        self.expires = 0
        self.http: aiohttp.ClientSession | None = None

    async def open(self):
        token = base64.b64encode(f"opencode:{OC_PASSWORD}".encode()).decode()
        self.http = aiohttp.ClientSession(
            headers={"Authorization": f"Basic {token}"}, timeout=aiohttp.ClientTimeout(total=120)
        )

    async def close(self):
        if self.http:
            await self.http.close()

    async def models(self):
        if time.monotonic() >= self.expires:
            try:
                async with self.http.get(OC_URL + "/api/model", timeout=8) as r:
                    r.raise_for_status()
                    rows = (await r.json())["data"]
                # Never relay OpenCode's settings, credentials or provider configuration.
                catalog = {f"{m['providerID']}/{m['id']}": m.get("name") or m["id"]
                           for m in rows if m.get("type", "chat") == "chat"}
                if catalog:
                    self.catalog = catalog
                self.expires = time.monotonic() + (60 if catalog else 5)
            except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError):
                self.expires = time.monotonic() + 5
        return self.catalog or {DEFAULT_MODEL: DEFAULT_MODEL}

    async def ask(self, prompt, model_id=DEFAULT_MODEL):
        # Stateless: never include personal session instructions in songs or news.
        provider, model = model_id.split("/", 1)
        for attempt in range(3):
            async with self.http.post(
                OC_URL + "/api/experimental/generate/text",
                json={"prompt": prompt, "model": {"providerID": provider, "id": model}},
            ) as r:
                data = await r.json(content_type=None)
                if r.status >= 400:
                    if data.get("_tag") == "ModelNotFoundError" and attempt < 2:
                        await asyncio.sleep(2)
                        continue
                    raise RuntimeError(f"OpenCode HTTP {r.status}")
                text = data["data"]["text"].strip()
                if text:
                    return text
        raise RuntimeError("Empty OpenCode response")

    async def write(self, t, genre, recent):
        s = t.settings
        length = s["length"] or 180
        vocals = {
            "instrumental": "Instrumental. No vocals at all.",
            "de": "Vocals with German lyrics.",
            "en": "Vocals with English lyrics.",
            "auto": "Decide what suits the genre: vocals with English lyrics, or instrumental.",
        }[s["vocals"]]
        arc = random.choice(("open on the hook, strip it back and rebuild", "unfold slowly in layers",
                             "two contrasting peaks with a sparse interlude", "a late harmonic surprise",
                             "call and response between two contrasting timbres", "start percussion-only"))
        color = random.choice(("wistful", "playful", "restless", "radiant", "nocturnal", "weightless"))
        variance = s["variance"]
        if variance < 20:
            direction = "Stay very close to the given sound and request. Only change melody, title and lyrics."
        elif variance <= 50:
            direction = f"Stay in genre. Explore {color} textures and this arrangement: {arc}."
        else:
            direction = (f"Reinterpret the starting style ({s['genre']}) in the target genre above. "
                         f"Vary instrumentation, groove and mood boldly. Try {color} textures; {arc}. "
                         "The listener's style is inspiration, not a limit. Keep their subject matter.")
        prompt = f"""You write songs for an endless AI radio station. The music model (ACE Music) reads an English
description ("caption") of the sound and lyrics with section tags, and renders the full song.

Genre: {genre["name"]}. Base sound: {genre["caption"] or "(none, follow the listener wishes)"}
Listener wishes (may be written in German): {s["extra"] or "none"}
Vocals: {vocals}
Tempo: {f"exactly {s['bpm']} BPM" if s["bpm"] else (f"your choice, typical for the genre is around {genre['bpm']} BPM" if genre.get("bpm") else "your choice")}
Length: about {length // 60} min {length % 60:02d} s
Variation budget {variance}/100. {direction}
Explicit vocals, length and fixed BPM are mandatory at every variation level.
Recent tracks including upcoming ones: avoid repeating titles or hooks.
{chr(10).join("- " + x for x in recent) or "- (nothing yet)"}

Return one JSON object: {{"title": "...", "caption": "...", "lyrics": "...", "instrumental": true|false}}
Rules:
- caption: English, 250-450 characters, describing what a listener hears: genre, main instruments,
  voice (gender, register, manner) or the word "instrumental", mood and energy arc, production.
  Respect the variation budget. No artist or band
  names. No contradictions. Include the tempo if one is given.
- lyrics: every section starts with a tag in square brackets plus a short arrangement note after a dash,
  e.g. [Verse 1 - Soft Female Vocal, Piano Only] or [Chorus - Full Band, Stacked Harmonies].
  Write the chorus out in full every time it returns. Enough lines for the length (about 3 minutes:
  intro, two verses, pre-chorus, three choruses, bridge, outro). Singable lines of similar length,
  one phrase per line, no numbering, no emoji. Background vocals in parentheses.
- If instrumental: lyrics contain only section tags with arrangement notes, no sung lines.
- title: short and original, in the language of the lyrics (instrumental: English or German).
Answer with valid JSON only."""
        note = ""
        for _ in range(2):
            text = await self.ask(prompt + note, s["model"])
            try:
                a = json.loads(text[text.index("{") : text.rindex("}") + 1], strict=False)
                title, caption, lyrics = str(a["title"]).strip(), str(a["caption"]).strip(), str(a.get("lyrics", ""))
                if not title or len(caption) < 40:
                    raise ValueError("title or caption empty")
                lyrics = lyrics.strip()
                if s["vocals"] == "instrumental":
                    lyrics = "\n".join(re.findall(r"^\[[^\]\n]+\]", lyrics, re.M))
                room = 4000 - len(caption)
                if len(lyrics) > room:  # Grenze von ACE Music: 4096 Zeichen zusammen
                    lyrics = lyrics[:room].rsplit("\n[", 1)[0]
                return title[:120], caption, lyrics, s["vocals"] == "instrumental" or bool(a.get("instrumental")) or not re.search(
                    r"^(?!\s*\[)\S", lyrics, re.M
                )
            except (ValueError, KeyError, TypeError) as e:
                note = f"\n\nYour previous answer failed ({e!r}). Answer with the JSON object only."
        raise RuntimeError("Textmodell lieferte kein gültiges JSON")


# --------------------------------------------------------------------------- Lieder


def load_genres():
    return json.loads((HERE / "genres.json").read_text(encoding="utf-8"))


SPECIAL = [
    {"category": "Spezial", "name": "Zufall", "caption": "", "bpm": None},
    {"category": "Spezial", "name": "Frei (nur eigener Prompt)", "caption": "", "bpm": None},
]

DEFAULTS = {"genre": "Melodic House", "vocals": "auto", "bpm": None, "length": None, "extra": "",
            "model": DEFAULT_MODEL, "variance": 35, "tts": DEFAULT_TTS}


def choose_genre(settings, recent):
    genres = load_genres()
    name = settings["genre"]
    base = next((g for g in genres + SPECIAL if g["name"] == name), genres[0])
    mix = max(0, (settings["variance"] - 50) / 50)
    if name != "Zufall" and random.random() >= mix:
        return base
    pool = [g for g in genres if g["name"] not in recent and g["name"] != name]
    neighbors = [g for g in pool if g["category"] == base["category"]]
    if neighbors and random.random() >= mix:
        return random.choice(neighbors)
    return random.choice(pool or genres)


@dataclass
class Track:
    settings: dict
    rev: int
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    seed: int = field(default_factory=lambda: random.randrange(1, 2**31))
    created: float = field(default_factory=time.time)
    status: str = "wartet"  # wartet, schreibt, komponiert, bereit, fehler
    stage: str = ""
    genre: str = ""
    title: str = ""
    caption: str = ""
    lyrics: str = ""
    instrumental: bool = True
    meta: dict = field(default_factory=dict)
    planned: float = 0.0
    rendered: float = 0.0
    duration: float = 0.0
    aired: float | None = None
    error: str = ""
    ace_id: str = ""
    bulletin: bool = False
    data: bytes = b""

    @property
    def dir(self):
        return CACHE / self.id

    def file(self, fmt):
        return self.dir / f"download.{fmt}"

    def public(self, position=None):
        progress = 0.0
        if self.status == "bereit":
            progress = 1.0
        elif self.planned:
            progress = min(0.99, self.rendered / self.planned)
        d = {
            "id": self.id,
            "bulletin": self.bulletin,
            "status": self.status,
            "stage": self.stage,
            "genre": self.genre or self.settings.get("genre"),
            "title": self.title,
            "caption": self.caption,
            "lyrics": self.lyrics,
            "instrumental": self.instrumental,
            "bpm": self.meta.get("bpm"),
            "key": self.meta.get("keyscale"),
            "language": self.meta.get("language"),
            "duration": round(self.duration or self.planned, 1),
            "progress": round(progress, 3),
            "created": self.created,
            "aired": self.aired,
            "error": self.error,
            "downloads": self.status == "bereit" and self.file("mp3").exists(),
        }
        if position is not None:
            d["position"] = round(position, 2)
        return d

    def remove(self):
        shutil.rmtree(self.dir, ignore_errors=True)
        self.data = b""


# --------------------------------------------------------------------------- Hörer


class Listener:
    def __init__(self, resp, icy):
        self.resp = resp
        self.icy = icy
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=40)
        self.until_meta = METAINT
        self.sent_title = None
        self.dead = False

    def push(self, chunk):
        try:
            self.queue.put_nowait(chunk)
        except asyncio.QueueFull:
            self.dead = True  # zu langsam, wird getrennt

    async def write(self, chunk, title):
        if not self.icy:
            await self.resp.write(chunk)
            return
        out = bytearray()
        while chunk:
            part, chunk = chunk[: self.until_meta], chunk[self.until_meta :]
            out += part
            self.until_meta -= len(part)
            if self.until_meta == 0:
                if title != self.sent_title:
                    meta = f"StreamTitle='{title.replace(chr(39), '’')}';".encode()
                    meta += b"\0" * (-len(meta) % 16)
                    out += bytes([len(meta) // 16]) + meta
                    self.sent_title = title
                else:
                    out += b"\0"
                self.until_meta = METAINT
        await self.resp.write(bytes(out))


# --------------------------------------------------------------------------- Sender


class Station:
    def __init__(self):
        self.ws = Workstation()
        self.ace = Ace(self.ws)
        self.writer = Writer()
        self.settings = dict(DEFAULTS)
        self.rev = 0
        self.on = False
        self.status = "Sender aus."
        self.error = ""
        self.error_at = 0.0
        self.played: deque[Track] = deque()  # [0] = läuft/lief zuletzt
        self.queue: list[Track] = []  # fertige Lieder in Sendereihenfolge, am Ende evtl. das entstehende
        self.playing: Track | None = None
        self.offset = 0
        self.prod_task: asyncio.Task | None = None
        self.listeners: set[Listener] = set()
        self.ring: deque[bytes] = deque(maxlen=BURST)
        self.last_listen = 0.0
        self.silence = b""
        self.tasks = []
        self.kick = asyncio.Event()
        self.count = 0
        self.bulletin = None
        self.news_task = None
        self.news_status = ""
        self.news_retry = 0
        self.history = news.History(HOME / ".local/state/flash-radio/news.json")
        self.songs_since_news = 2  # erste Ausgabe beim ersten vollen Vorrat
        self.mix_task = None
        self.mix_pair = None
        self.mix = b""
        self.prefix = b""
        self.announced = None
        # ACE Music and Fish S2 Pro do not fit into 12 GB together.
        self.gpu_lock = asyncio.Lock()

    # ---- Lebenszyklus

    async def start(self):
        shutil.rmtree(CACHE, ignore_errors=True)
        CACHE.mkdir(parents=True, exist_ok=True)
        self.silence = await make_silence()
        await self.ace.open()
        await self.writer.open()
        self.tasks = [
            asyncio.create_task(self.broadcaster()),
            asyncio.create_task(self.producer()),
            asyncio.create_task(self.watchdog()),
        ]

    async def stop(self):
        if self.mix_task:
            self.mix_task.cancel()
            await asyncio.gather(self.mix_task, return_exceptions=True)
        for t in self.tasks:
            t.cancel()
        await self.power(False, "Dienst beendet")
        await self.ace.close()
        await self.writer.close()
        shutil.rmtree(CACHE, ignore_errors=True)

    def report(self, msg):
        if msg != self.status:
            log.info(msg)
        self.status = msg

    def fail(self, msg):
        log.warning(msg)
        self.error, self.error_at = msg, time.time()

    async def power(self, on, reason=""):
        if on == self.on:
            return
        self.on = on
        if on:
            self.last_listen = time.time()
            self.error = ""
            self.report("Sender startet …")
            self.kick.set()
            return
        self.report(f"Sender aus{f' ({reason})' if reason else ''}.")
        self.announced = None
        await self.cancel_news()
        self.songs_since_news = 2
        await self.drop_queue()
        await self.ace.shutdown()
        self.ws.state = "unbekannt"

    async def drop_queue(self, stale_only=False):
        """Wartende Lieder verwerfen (nur die mit alten Einstellungen, wenn stale_only)."""
        for t in list(self.queue):
            if stale_only and (t.rev == self.rev or t.status == "bereit"):
                continue
            if t.status != "bereit" and self.prod_task and not self.prod_task.done():
                self.prod_task.cancel()
                await asyncio.wait({self.prod_task})
            t.remove()
            with contextlib.suppress(ValueError):
                self.queue.remove(t)

    def ready(self):
        return [t for t in self.queue if t.status == "bereit"]

    def fresh(self):
        return [t for t in self.ready() if t.rev == self.rev]

    async def apply(self, new):
        if not isinstance(new, dict):
            raise ValueError("Invalid settings")
        if "model" in new and new["model"] != self.settings["model"]:
            if new["model"] not in await self.writer.models():
                raise ValueError("Unknown OpenCode model")
        new = {**self.settings, **new}
        s = dict(self.settings)
        s["model"] = new["model"]
        s["variance"] = max(0, min(100, int(new["variance"])))
        genres = {g["name"] for g in load_genres() + SPECIAL}
        if new.get("genre") in genres:
            s["genre"] = new["genre"]
        if new.get("vocals") in ("auto", "instrumental", "de", "en"):
            s["vocals"] = new["vocals"]
        bpm = new.get("bpm")
        s["bpm"] = max(40, min(220, int(bpm))) if bpm not in (None, "", 0, "0") else None
        length = new.get("length")
        s["length"] = max(30, min(600, int(length))) if length not in (None, "", 0, "0") else None
        s["extra"] = str(new.get("extra", ""))[:600].strip()
        if new.get("tts") in news.ENGINES:
            s["tts"] = new["tts"]
        if s["tts"] != self.settings["tts"]:
            # A new voice only affects the next bulletin; queued music stays.
            self.settings = dict(self.settings, tts=s["tts"])
            await self.cancel_news()
        if s != self.settings:
            self.settings = s
            self.rev += 1
            await self.cancel_news()
            await self.drop_queue(stale_only=True)  # nächste Lieder mit den neuen Einstellungen
            self.kick.set()

    # ---- Produktion

    async def cancel_news(self):
        if self.news_task:
            self.news_task.cancel()
            await asyncio.gather(self.news_task, return_exceptions=True)
            self.news_task = None
        if self.bulletin:
            self.bulletin.remove()
            self.bulletin = None
        self.news_status = ""
        self.news_retry = 0

    def schedule_news(self):
        if (self.on and self.playing and len(self.fresh()) >= 2 and self.songs_since_news >= 2
                and not self.bulletin and time.monotonic() >= self.news_retry
                and (not self.news_task or self.news_task.done())):
            self.news_task = asyncio.create_task(self.make_news())

    async def fish_start(self):
        """Swap ACE Music out of VRAM. Caller holds gpu_lock, so no song is being produced."""
        self.news_status = "Grafikkarte wird für Fish S2 Pro freigemacht …"
        await self.ace.shutdown(force=True)
        free, hogs = await self.ace.gpu()
        if free < FISH_VRAM_MB:
            raise Busy(f"Fish S2 Pro: nur {free / 1024:.1f} GB frei" + (f" ({hogs})" if hogs else ""))
        rc, _, err = await ssh(f"systemctl --user start {FISH_UNIT}", timeout=30)
        if rc:
            raise RuntimeError("Fish S2 Pro: " + last_line(err))

    async def fish_stop(self):
        # audio.cpp loads lazily, so a restart releases the VRAM for ACE Music.
        rc, _, err = await ssh(f"systemctl --user restart {FISH_UNIT}", timeout=60)
        if rc:
            log.warning("Fish S2 Pro gibt den Grafikspeicher nicht frei: %s", last_line(err))
        else:
            self.ace.released = True
        self.kick.set()

    def show(self, current, upcoming):
        """What the hosts know about the music: songs since the last bulletin and the next one."""
        def card(x):
            words = [line for line in x.lyrics.splitlines() if line.strip() and not line.lstrip().startswith("[")]
            return {"titel": x.title, "genre": news.genre_name(x.genre), "beschreibung": x.caption[:360],
                    "gesang": "instrumental" if x.instrumental else f"Gesang ({x.meta.get('language') or 'mit Text'})",
                    "textauszug": " / ".join(words[:3])[:200], "bpm": x.meta.get("bpm")}
        played = []
        for x in self.played:
            if x.bulletin or len(played) == 3:
                break
            played.append(card(x))
        if current not in self.played:
            played.insert(0, card(current))
        return {"played": played, "next": card(upcoming)}

    async def make_news(self):
        engine = self.settings["tts"]
        t = Track({}, self.rev, bulletin=True, title="Flash Nachrichten", genre="Berlin · Deutschland · Welt",
                  instrumental=False,
                  caption=f"Kerstin & Thorsten · {news.ENGINES[engine].split(' · ')[0]} · tagesschau.de / rbb · t3n · Wetter: Open-Meteo")
        fish = engine == "fish"
        swapped = False
        try:
            # The lock is taken while the producer is idle (two songs ready) and keeps it from
            # starting ACE Music again until Fish has finished and released the VRAM.
            async with (self.gpu_lock if fish else contextlib.nullcontext()), asyncio.timeout(540 if fish else 300):
                try:
                    t.dir.mkdir(parents=True, exist_ok=True)
                    master = t.dir / "master.flac"
                    while True:
                        if not self.fresh() or not self.playing:
                            raise news.NothingNew
                        current, upcoming = self.playing, self.fresh()[0]
                        self.news_status = "Nachrichten und Wetter werden zusammengestellt …"
                        turns, t.meta["stories"], pronunciations = await news.script(
                            self.writer, self.history, self.settings["model"], self.show(current, upcoming))
                        if self.playing is not current or not self.fresh() or self.fresh()[0] is not upcoming:
                            continue  # the song changed while the hosts were writing
                        if fish and not swapped:
                            swapped = True
                            await self.fish_start()
                        self.news_status = "Kerstin und Thorsten sprechen die Nachrichten ein …"
                        # The bulletin starts during the outgoing song, before its last frame.
                        left = (len(current.data) - self.offset) / BYTES_PER_S
                        voice_at = time.time() + max(0, left - NEWS_FADE) + news.VOICE_MS / 1000
                        t.meta["clock"] = news.clock(voice_at)
                        outro = news.signoff(upcoming.genre, news.introduced(turns, upcoming.title))
                        script = [dict(who=0, text=f"{t.meta['clock']} {news.opening(current.genre)}", kind="station", sound=None),
                                  *turns, dict(who=1 - turns[-1]["who"], text=outro, kind="station", sound=None)]
                        t.lyrics = "\n\n".join(f"{news.SPEAKERS[x['who']]}: {x['text']}" + (f" [{x['sound']}]" if x["sound"] else "")
                                                for x in script)
                        await news.render(script, master, run, [*SSH, WS_SSH], pronunciations, engine)
                        t.data = await encode(master, t.dir / "stream.mp3")
                        t.duration = len(t.data) / BYTES_PER_S
                        await tag(t, master)
                        # Titles are named on air: a slow render that outlasts the song must start over.
                        if self.fresh() and self.fresh()[0] is upcoming and self.playing is current:
                            break
                    master.unlink()
                    t.status = "bereit"
                    self.bulletin = t
                    self.news_status = ""
                    log.info("Nachrichten (%s): %.1f s in %.1f s produziert", engine, t.duration, time.time()-t.created)
                finally:
                    if swapped:
                        # Release the VRAM before the producer may restart ACE Music.
                        await asyncio.shield(self.fish_stop())
        except news.NothingNew:
            self.news_status = "Keine neuen Meldungen · nächster Abgleich in fünf Minuten"
            self.news_retry = time.monotonic() + 300
        except Exception:
            log.exception("Nachrichten ausgefallen")
            self.news_status = "Nachrichten gerade nicht verfügbar – Musik läuft weiter."
            self.news_retry = time.monotonic() + 120
        finally:
            if self.bulletin is not t:
                t.remove()

    async def producer(self):
        failures = 0
        while True:
            self.schedule_news()
            if not self.on or len(self.fresh()) >= AHEAD:
                self.kick.clear()
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self.kick.wait(), 2)
                continue
            if self.gpu_lock.locked():
                self.report("Fish S2 Pro spricht die Nachrichten, ACE Music pausiert …")
            async with self.gpu_lock:
                if not self.on or len(self.fresh()) >= AHEAD:
                    continue
                t = Track(dict(self.settings), self.rev)
                self.queue.append(t)
                self.prod_task = asyncio.create_task(self.produce(t))
                await asyncio.wait({self.prod_task})
            if self.prod_task.cancelled():
                continue
            exc = self.prod_task.exception()
            if exc is None:
                if t.rev == self.rev:
                    for old in self.ready():
                        if old.rev != self.rev and old is not self.announced:
                            self.queue.remove(old)
                            old.remove()
                failures = 0
                self.error = ""
                continue
            t.status, t.error = "fehler", str(exc)
            t.remove()
            with contextlib.suppress(ValueError):
                self.queue.remove(t)
            failures += 1
            self.fail(str(exc) if isinstance(exc, (Busy, RuntimeError)) else f"{type(exc).__name__}: {exc}")
            if not isinstance(exc, (Busy, RuntimeError)):
                log.exception("Produktion", exc_info=exc)
            wait = 30 if isinstance(exc, Busy) else min(120, 10 * failures)
            self.report(f"Fehler – neuer Versuch in {wait} s.")
            self.kick.clear()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.kick.wait(), wait)

    def recent_titles(self):
        return [f"{x.title} ({x.genre}): {x.caption}" for x in self.queue + list(self.played)[:KEEP]
                if x.title and not x.bulletin]

    async def produce(self, t: Track):
        try:
            await self._produce(t)
        except asyncio.CancelledError:
            if t.ace_id:
                with contextlib.suppress(Exception):
                    await asyncio.shield(self.ace.forget(t.ace_id))
            t.remove()
            raise
        except BaseException:
            if t.ace_id:
                with contextlib.suppress(Exception):
                    await self.ace.forget(t.ace_id)
            raise

    async def _produce(self, t: Track):
        s = t.settings
        genre = choose_genre(s, {x.genre for x in self.queue + list(self.played)[:4]})
        t.genre = genre["name"] if genre["caption"] else "Frei"
        if not genre["caption"] and not s["extra"]:
            raise Busy("„Frei“ braucht einen eigenen Prompt.")

        await self.ace.ensure_ready(self.report)
        workspace = await self.ace.purge()  # hier läuft keine andere Radio-Produktion

        t.status = "schreibt"
        self.report(f"Schreibe das nächste Lied ({t.genre}) …")
        try:
            t.title, t.caption, t.lyrics, t.instrumental = await self.writer.write(t, genre, self.recent_titles())
        except Exception as e:  # noqa: BLE001 - ohne Textmodell instrumental weiter
            log.warning("Songtext: %s", e)
            self.count += 1
            t.title = f"{t.genre} #{self.count}"
            t.caption = ", ".join(x for x in (genre["caption"], s["extra"], "instrumental") if x)
            if s["bpm"]:
                t.caption += f", {s['bpm']} BPM"
            t.lyrics, t.instrumental = "", True
            if s["vocals"] in ("de", "en"):
                self.fail(f"Kein Textmodell erreichbar, dieses Lied wird instrumental ({e}).")

        body = {"caption": t.caption, "lyrics": t.lyrics, "seed": t.seed, "workspace": workspace}
        if s["length"]:
            body["duration"] = s["length"]
        else:
            body["max_duration"] = MAX_AUTO_LEN
        if s["bpm"]:
            body["bpm"] = s["bpm"]  # fest; bei "Auto" entscheiden Text und Modell (mehr Abwechslung)
        sess = await self.ace.post("/api/sessions", body)
        t.ace_id = sess["id"]
        t.status, t.stage = "komponiert", "plan"
        self.report(f"Komponiere „{t.title}“ …")
        since, last_error = 0, ""
        while True:
            page = await self.ace.get(f"/api/sessions/{t.ace_id}/events?since={since}")
            for ev in page.get("events", []):
                since = ev.get("seq", since)
                kind = ev.get("event")
                if kind == "metadata":
                    t.meta = ev.get("metadata") or {}
                    t.planned = float(t.meta.get("duration") or 0)
                elif kind == "audio":
                    t.rendered = ev.get("end", 0) / ev.get("sample_rate", 48000)
                    t.stage = "audio"
                elif kind == "lm_progress":
                    t.stage = ev.get("stage", t.stage)
                elif kind == "error":
                    last_error = ev.get("message", "")
            status = page.get("status")
            if status == "complete":
                break
            if status in ("failed", "stopped"):
                raise RuntimeError(f"ACE Music: Lied {status}" + (f" – {last_error[:300]}" if last_error else ""))
            await asyncio.sleep(1 if page.get("events") else 1.5)

        t.dir.mkdir(parents=True, exist_ok=True)
        master = t.dir / "master.flac"
        await self.ace.download(f"/api/sessions/{t.ace_id}/flac", master)
        await self.ace.forget(t.ace_id)
        t.ace_id = ""
        t.data = await encode(master, t.dir / "stream.mp3")
        t.duration = len(t.data) / BYTES_PER_S
        await tag(t, master)
        master.unlink(missing_ok=True)
        t.status = "bereit"
        self.report(f"„{t.title}“ ist fertig.")
        log.info("fertig: %s | %s | %.0f s", t.title, t.genre, t.duration)

    # ---- Ausstrahlung

    def upcoming(self):
        if self.bulletin and time.time() - self.bulletin.created > 900:
            self.bulletin.remove()
            self.bulletin = None
        return self.announced or self.bulletin or next((t for t in self.fresh() or self.ready() if t.data), None)

    def advance(self, prefix=b""):
        """Ab dem ersten hörbaren Frame ist der Folgetitel fest auf Sendung."""
        nxt = self.upcoming()
        # A skip, delayed render or missed crossfade can change the minute.
        # Discard the whole mix before airing anything or recording stories.
        if nxt and nxt.bulletin and nxt.meta.get("clock") and (
                nxt.meta["clock"] != news.clock(time.time() + news.VOICE_MS / 1000)):
            nxt.remove()
            self.bulletin = None
            prefix = b""
            nxt = self.upcoming()
        self.prefix = prefix
        self.mix = b""
        self.mix_pair = None
        if nxt:
            if nxt.bulletin:
                self.announced = next(iter(self.fresh()), None)
                self.bulletin = None
                if nxt.meta.get("stories"):
                    self.history.aired(nxt.meta["stories"])
                self.songs_since_news = 0
            else:
                self.announced = None
                self.queue.remove(nxt)
                self.songs_since_news += 1
            self.playing, self.offset = nxt, 0
            nxt.aired = time.time()
            self.played.appendleft(nxt)
            while len(self.played) > KEEP:
                self.played.pop().remove()
            self.kick.set()  # Produktion des nächsten anstoßen
            log.info("on air: %s", nxt.title)
        else:
            self.playing = None

    def next_chunk(self):
        if self.playing is None or self.offset >= len(self.playing.data):
            self.advance()
        p = self.playing
        if p is None:
            return self.silence
        if self.mix and self.mix_pair == (p.id, getattr(self.upcoming(), "id", None)) and \
                len(p.data) - self.offset == len(self.mix):
            self.advance(self.mix)
            p = self.playing
        # Der Mix kann mitten im 480-ms-Block enden.
        end = self.offset + CHUNK
        chunk = self.prefix[self.offset:end] + p.data[max(self.offset, len(self.prefix)):end]
        self.offset += CHUNK
        if len(chunk) < CHUNK:
            chunk += self.silence[: CHUNK - len(chunk)]
        return chunk

    def title(self):
        if self.playing:
            return f"{self.playing.title} – {self.playing.genre}"
        return "Flash Radio – das nächste Lied entsteht gerade"

    async def broadcaster(self):
        loop = asyncio.get_running_loop()
        t0, n = loop.time(), 0
        while True:
            self.prepare_mix()
            chunk = self.next_chunk()
            self.ring.append(chunk)
            for lis in list(self.listeners):
                lis.push(chunk)
            n += 1
            delay = t0 + n * CHUNK_S - loop.time()
            if delay < -2:  # Hänger: Takt neu ansetzen statt aufzuholen
                t0, n, delay = loop.time(), 0, 0
            await asyncio.sleep(max(0.0, delay))

    def prepare_mix(self):
        p = self.playing
        if not p or not self.on or (self.mix_task and not self.mix_task.done()):
            return
        left = len(p.data) - self.offset
        if not 2 * CHUNK <= left <= 20 * BYTES_PER_S:
            return
        nxt = self.upcoming()
        if not nxt or self.mix_pair == (p.id, nxt.id):
            return
        self.mix_pair = (p.id, nxt.id)
        self.mix = b""
        seconds = 1.8 if p.bulletin else NEWS_FADE if nxt.bulletin else 7
        size = min(int(seconds * BYTES_PER_S), len(nxt.data)//3, left - 2*CHUNK)
        size -= (size - left) % CHUNK
        if size >= CHUNK:
            self.mix_task = asyncio.create_task(self.build_mix(p, nxt, size))

    async def build_mix(self, p, nxt, size):
        # Ein Frame Vorlauf gleicht die LAME-Verzögerung aus. MP3 ohne Bitreservoir
        # erlaubt den Wechsel auf die Originalframes direkt nach dem Mix.
        samples = size // FRAME * 1152
        start = (len(p.data)-size)//FRAME * 1152
        fade = f"[a][b]acrossfade=ns={samples}:c1=qsin:c2=qsin"
        if nxt.bulletin:
            # Erst Platz für den Hook schaffen, dann ein leises Musikbett unter der Anmoderation.
            duration = samples / 48000
            fade = (f"[a]volume='pow(10,(-10*min(t/1.4,1)-10*clip((t-1.4)/2.5,0,1))/20)':eval=frame,"
                    f"afade=t=out:st={duration*.62}:d={duration*.38}[bed];"
                    "[bed][b]amix=inputs=2:duration=longest:normalize=0,alimiter=limit=0.93:level=0:latency=1")
        try:
            rc, data, err = await run(
                "ffmpeg", "-v", "error", "-i", str(p.file("mp3")), "-i", str(nxt.file("mp3")),
                "-filter_complex", f"[0:a]atrim=start_sample={start-47},asetpts=PTS-STARTPTS[a];"
                "[1:a]asetpts=PTS-STARTPTS[b];"
                f"{fade},atrim=end_sample={samples+1152}",
                "-c:a", "libmp3lame", "-b:a", "192k", "-reservoir", "0", "-write_xing", "0",
                "-id3v2_version", "0", "-map_metadata", "-1", "-f", "mp3", "pipe:1", binary=True, timeout=10)
            if rc or len(data) < size+FRAME:
                raise RuntimeError(err[-200:])
            if self.mix_pair == (p.id, nxt.id):
                self.mix = data[FRAME:FRAME+size]
        except Exception:
            log.exception("Überblendung entfällt")

    async def watchdog(self):
        while True:
            await asyncio.sleep(10)
            now = time.time()
            if self.listeners:
                self.last_listen = now
            elif self.on and now - self.last_listen > IDLE_OFF:
                idle = f"{IDLE_OFF // 60} min" if IDLE_OFF >= 60 else f"{IDLE_OFF} s"
                await self.power(False, f"seit {idle} hört niemand zu")
            if self.on and self.ace.tunnel and self.ace.tunnel.returncode is not None:
                log.info("Tunnel weg, wird beim nächsten Lied neu aufgebaut")
                self.ace.tunnel = None

    def skip(self):
        if (self.ready() or self.bulletin) and self.playing:
            self.offset = len(self.playing.data)
            return True
        return False

    def state(self):
        cur = None
        if self.playing:
            cur = self.playing.public(position=self.offset / BYTES_PER_S)
        return {
            "now": time.time(),
            "on": self.on,
            "status": self.status,
            "error": self.error,
            "error_at": self.error_at,
            "workstation": self.ws.state,
            "ace": "läuft" if self.ace.started_by_us else "",
            "listeners": len(self.listeners),
            "settings": self.settings,
            "voices": news.ENGINES,
            "rev": self.rev,
            "current": cur,
            "news": self.news_status,
            "news_retry": max(0, int(self.news_retry - time.monotonic())),
            "stories_today": len(self.history.recent()),
            "queue": ([self.bulletin.public()] if self.bulletin else []) + [
                dict(t.public(), reserve=t.rev != self.rev) for t in self.queue],
            "ahead": AHEAD,
            "playlist": [t.public() for t in self.played],
            "keep": KEEP,
            "idle_off": IDLE_OFF,
            "lag": BURST * CHUNK_S,
        }

    def find(self, tid):
        if self.bulletin and self.bulletin.id == tid:
            return self.bulletin
        for t in list(self.played) + self.queue:
            if t.id == tid:
                return t
        return None


# --------------------------------------------------------------------------- Audio


async def encode(src: Path, dst: Path) -> bytes:
    rc, _, err = await run(
        "ffmpeg", "-v", "error", "-y", "-i", str(src), "-map", "0:a:0", "-ar", "48000", "-ac", "2",
        "-c:a", "libmp3lame", "-b:a", f"{BITRATE}k", "-reservoir", "0", "-write_xing", "0", "-id3v2_version", "0",
        "-map_metadata", "-1", "-f", "mp3", str(dst), timeout=300,
    )  # fmt: skip
    if rc:
        raise RuntimeError("ffmpeg: " + last_line(err))
    data = dst.read_bytes()
    data = data[: len(data) // FRAME * FRAME]
    for i in range(0, len(data), FRAME * 50):  # Stichprobe: Frame-Sync an jeder Grenze
        if data[i] != 0xFF or data[i + 1] & 0xE0 != 0xE0:
            raise RuntimeError("MP3 ist nicht Frame-ausgerichtet")
    return data


async def make_silence() -> bytes:
    path = CACHE / "silence.mp3"
    rc, _, err = await run(
        "ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", "3",
        "-c:a", "libmp3lame", "-b:a", f"{BITRATE}k", "-reservoir", "0", "-write_xing", "0",
        "-id3v2_version", "0", "-f", "mp3", str(path),
    )  # fmt: skip
    if rc:
        raise RuntimeError("ffmpeg (Stille): " + last_line(err))
    data = path.read_bytes()
    path.unlink()
    chunk = data[FRAME * 10 : FRAME * 10 + CHUNK]
    if len(chunk) != CHUNK or chunk[0] != 0xFF:
        raise RuntimeError("Stille-Frames unerwartet")
    return chunk


async def tag(t: Track, master: Path):
    meta = [
        "-metadata", f"title={t.title}", "-metadata", "artist=Flash Radio",
        "-metadata", "album=ACE Music V1 Flash", "-metadata", f"genre={t.genre}",
        "-metadata", f"comment={t.caption}", "-metadata", f"date={time.strftime('%Y')}",
    ]  # fmt: skip
    if t.lyrics and not t.instrumental:
        meta += ["-metadata", f"lyrics={t.lyrics}"]
    jobs = [
        run("ffmpeg", "-v", "error", "-y", "-i", str(t.dir / "stream.mp3"), "-c", "copy", "-write_xing", "0",
            "-id3v2_version", "3", *meta, str(t.file("mp3")), timeout=60),
        run("ffmpeg", "-v", "error", "-y", "-i", str(master), "-c", "copy", *meta, str(t.file("flac")), timeout=60),
    ]  # fmt: skip
    for rc, _, err in await asyncio.gather(*jobs):
        if rc:
            raise RuntimeError("ffmpeg (Tags): " + last_line(err))
    (t.dir / "stream.mp3").unlink(missing_ok=True)


# --------------------------------------------------------------------------- Web


routes = web.RouteTableDef()


@routes.get("/")
async def index(request):
    return web.FileResponse(HERE / "static/index.html", headers={"Cache-Control": "no-cache"})


@routes.get("/api/state")
async def api_state(request):
    return web.json_response(request.app["station"].state())


@routes.get("/api/genres")
async def api_genres(request):
    return web.json_response(load_genres() + SPECIAL)


@routes.get("/api/models")
async def api_models(request):
    catalog = await request.app["station"].writer.models()
    return web.json_response([{"id": key, "name": label} for key, label in catalog.items()])


@routes.post("/api/settings")
async def api_settings(request):
    st = request.app["station"]
    try:
        await st.apply(await request.json())
    except (ValueError, TypeError) as e:
        return web.json_response({"error": str(e)}, status=400)
    return web.json_response(st.state())


@routes.post("/api/power")
async def api_power(request):
    st = request.app["station"]
    body = await request.json()
    await st.power(bool(body.get("on")), "von Hand" if not body.get("on") else "")
    return web.json_response(st.state())


@routes.post("/api/skip")
async def api_skip(request):
    st = request.app["station"]
    if not st.skip():
        return web.json_response({"error": "Das nächste Lied ist noch nicht fertig."}, status=409)
    return web.json_response(st.state())


@routes.get("/track/{tid}.{fmt}")
async def download(request):
    st = request.app["station"]
    t = st.find(request.match_info["tid"])
    fmt = request.match_info["fmt"]
    if not t or fmt not in ("mp3", "flac") or not t.file(fmt).exists():
        raise web.HTTPNotFound(text="Dieses Lied ist nicht mehr da.")
    name = slug(f"{t.title} ({t.genre})") + "." + fmt
    return web.FileResponse(
        t.file(fmt),
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"},
    )


@routes.get("/stream.mp3")
async def stream(request):
    st = request.app["station"]
    icy = request.headers.get("Icy-MetaData") == "1"
    resp = web.StreamResponse(
        headers={
            "Content-Type": "audio/mpeg",
            "Cache-Control": "no-cache, no-store",
            "icy-name": "Flash Radio",
            "icy-description": "ACE Music V1 Flash, live erzeugt",
            "icy-br": str(BITRATE),
            "icy-sr": "48000",
            "icy-pub": "0",
            "Access-Control-Allow-Origin": "*",
        }
    )
    if icy:
        resp.headers["icy-metaint"] = str(METAINT)
    await resp.prepare(request)
    lis = Listener(resp, icy)
    for chunk in list(st.ring):
        lis.push(chunk)
    st.listeners.add(lis)
    st.last_listen = time.time()
    if not st.on:
        await st.power(True)
    log.info("Hörer +1 (%s, %d gesamt)", request.remote, len(st.listeners))
    try:
        while not lis.dead:
            chunk = await lis.queue.get()
            await lis.write(chunk, st.title())
    except (ConnectionError, asyncio.CancelledError):
        pass
    finally:
        st.listeners.discard(lis)
        log.info("Hörer -1 (%d gesamt)", len(st.listeners))
    return resp


async def on_startup(app):
    st = Station()
    app["station"] = st
    await st.start()


async def on_cleanup(app):
    await app["station"].stop()


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    app = web.Application()
    app.add_routes(routes)
    app.router.add_static("/static/", HERE / "static")
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    web.run_app(app, host=LISTEN, port=PORT, print=None, shutdown_timeout=5)


if __name__ == "__main__":
    main()
