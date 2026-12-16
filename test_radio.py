import asyncio
import unittest
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

from radio import CHUNK, Station, Track, news, choose_genre, DEFAULTS


def song(value, rev=0):
    return Track({}, rev, status="bereit", data=bytes([value]) * CHUNK * 3)


class Rotation(unittest.IsolatedAsyncioTestCase):
    def test_berlin_clock(self):
        for utc, expected in [
            ("2026-12-15T23:00", "null Uhr"),
            ("2026-12-16T00:01", "ein Uhr eins"),
            ("2026-07-01T19:35", "einundzwanzig Uhr fünfunddreißig"),
            ("2026-03-29T00:59", "ein Uhr neunundfünfzig"),
            ("2026-03-29T01:00", "drei Uhr"),
        ]:
            stamp = news.datetime.fromisoformat(utc + "+00:00").timestamp()
            self.assertEqual(news.clock(stamp), f"Es ist {expected}.")

    def test_clock_checked_at_voice_start(self):
        with patch("radio.time.time", return_value=58):
            for stamp, valid in [(60, True), (0, False)]:
                s = Station()
                s.queue.append(song(1))
                item = s.bulletin = song(2)
                item.bulletin = True
                item.meta["clock"] = news.clock(stamp)
                s.advance(b"jingle")
                self.assertEqual(s.playing is item, valid)
                self.assertEqual(s.prefix, b"jingle" if valid else b"")
                self.assertEqual(s.songs_since_news, 0 if valid else 3)

    async def test_model_and_partial_settings(self):
        s = Station()
        s.writer.models = AsyncMock(return_value={"demo/writer": "Writer"})
        await s.apply({"model":"demo/writer", "variance":74, "length":180, "vocals":"de"})
        await s.apply({"genre":"Deep House"})
        self.assertEqual((s.settings["variance"], s.settings["model"], s.settings["length"]), (74, "demo/writer", 180))
        with self.assertRaises(ValueError):
            await s.apply({"model":"arbitrary/user-input"})
        self.assertEqual(s.settings["model"], "demo/writer")

    async def test_voice_change_keeps_music(self):
        s = Station()
        s.queue.append(song(1))
        s.cancel_news = AsyncMock()
        await s.apply({"tts": "fish"})
        await s.apply({"tts": "unknown"})
        self.assertEqual((s.settings["tts"], s.rev, len(s.queue)), ("fish", 0, 1))
        s.cancel_news.assert_awaited_once()

    async def test_german_revision(self):
        writer = AsyncMock()
        writer.ask.side_effect = ['{"Sendung":[{"text":"The Signal mit Deep House"}]}',
                                  '{"Sendung":[{"text":"The Signal mit tiefem Bass"}]}']
        result = await news.german_script(writer, "Redaktion", "model", ["The Signal"])
        self.assertEqual(result["Sendung"][0]["text"], "The Signal mit tiefem Bass")
        self.assertIn("Deep", writer.ask.call_args.args[0])
        self.assertNotIn('"The"', writer.ask.call_args.args[0])

    def test_pocket_station_name(self):
        lines = [news.OPENING, "Neues aus Washington.", news.SIGNOFF]
        spoken = news.spoken(lines, {"Washington": "Woschington"}, "pocket")
        self.assertIn("Fläsch News!", spoken[0])
        self.assertEqual(spoken[1], "Neues aus Woschington.")
        self.assertIn("Eh Ei Slopp", spoken[2])

    def test_title_pronunciation_is_for_speech_only(self):
        lines = ["Gleich kommt Midnight Signal Tower. Der Bass setzt spät ein."]
        extra = {"Midnight": "Mitternacht", "Midnight Signal Tower": "Midnait Siggnäl Tauer"}
        for engine in ("piper", "pocket"):
            self.assertEqual(news.spoken(lines, extra, engine, ["chat"]),
                             ["Gleich kommt Midnait Siggnäl Tauer. Der Bass setzt spät ein."])
        self.assertIn("Midnight Signal Tower", news.spoken(lines, extra, "fish", ["chat"])[0])
        self.assertIn("Midnight Signal Tower", lines[0])

    def test_fish_keeps_english_and_gets_tags(self):
        lines = [news.OPENING, "Neues aus Washington.", news.SIGNOFF]
        spoken = news.spoken(lines, {"Washington": "Woschington"}, "fish")
        self.assertEqual(spoken[0], "[upbeat] " + news.OPENING)
        self.assertEqual(spoken[1], "[professional broadcast tone] Neues aus Washington.")

    async def test_music_waits_for_fish(self):
        s = Station()
        s.on = True
        s.produce = AsyncMock()
        await s.gpu_lock.acquire()
        task = asyncio.create_task(s.producer())
        await asyncio.sleep(0.05)
        s.produce.assert_not_awaited()
        s.gpu_lock.release()
        await asyncio.sleep(0.05)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        s.produce.assert_awaited()

    async def test_fish_releases_vram_before_unlocking(self):
        s = Station()
        s.settings["tts"] = "fish"
        held = []
        s.fish_start = AsyncMock()
        s.fish_stop = AsyncMock(side_effect=lambda: held.append(s.gpu_lock.locked()))
        s.playing = song(1)
        s.queue.append(song(2))
        turn = dict(who=1, text="x", kind="chat", sound=None)
        with patch.object(news, "script", AsyncMock(return_value=([turn], [], {}))), \
                patch.object(news, "render", AsyncMock(side_effect=RuntimeError("stop"))):
            await s.make_news()
        s.fish_start.assert_awaited_once()
        self.assertEqual(held, [True])
        self.assertFalse(s.gpu_lock.locked())

    def test_show_turns_and_sounds(self):
        lines = ["Über Funk.", "Mit Funk und Bass im Radio!"]
        self.assertEqual(news.spoken(lines, {}, "piper", ["news", "chat"]), lines)
        for name in news.SOUNDS:
            self.assertTrue((news.HERE / "hooks" / "sfx" / f"{name}.wav").exists(), name)
        pcm = b"\1\0" * 4
        data = news.struct.pack("<II", 24000, len(pcm)) + pcm
        self.assertEqual(news.frames(data * 2), [(24000, pcm)] * 2)

    def test_variation_limits(self):
        recent = {"Disco", "Tech House", "Ambient"}
        self.assertEqual(choose_genre(dict(DEFAULTS, variance=0), recent)["name"], DEFAULTS["genre"])
        self.assertNotIn(choose_genre(dict(DEFAULTS, variance=100), recent)["name"], recent | {DEFAULTS["genre"]})

    def test_speech_preserves_copy_and_german_homographs(self):
        lines = [news.OPENING, "Über Funk aus Washington.", news.SIGNOFF]
        spoken = news.spoken(lines, {"Washington": "Woschington"})
        self.assertIn("Fläsch News!", spoken[0])
        self.assertEqual(spoken[1], "Über Funk aus Woschington.")
        self.assertIn("Flash News", lines[0])

    async def test_only_aired_news_persists_and_pins_the_announced_song(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "history.json"
            s = Station()
            s.history = news.History(path)
            story = dict(url="https://example.org/a", text="Streik legt Berliner Flughafen lahm", line="Streik am Flughafen.")
            s.bulletin = song(9)
            s.bulletin.bulletin = True
            s.bulletin.meta["stories"] = [story]
            s.queue = [song(1)]
            self.assertFalse(path.exists())
            s.advance()
            await s.apply({"genre": "Ibiza Sunrise Trance"})
            s.queue.append(song(2, s.rev))
            s.advance()
            self.assertEqual(s.playing.data[0], 1)
            recent = news.History(path).recent()
            self.assertTrue(news.known(dict(story, text="Neuer Titel"), recent))
            self.assertTrue(news.known(dict(story, url="b", text="Berliner Flughafen durch Streik lahmgelegt"), recent))
            self.assertFalse(news.known(dict(url="c", text="Berliner Schulen öffnen morgen"), recent))

    async def test_crossfade_splices_once_even_with_partial_chunk(self):
        s = Station()
        s.queue = [song(1), song(2)]
        s.advance()
        s.playing.data += bytes([1])*576
        s.mix_pair = (s.playing.id, s.queue[0].id)
        s.mix = bytes([3])*(CHUNK+576)
        self.assertEqual(b"".join(s.next_chunk() for _ in range(5)),
                         bytes([1])*2*CHUNK + bytes([3])*(CHUNK+576) + bytes([2])*(2*CHUNK-576))

    async def test_switch_during_playback(self):
        s = Station()
        s.queue = [song(1), song(2), song(3)]
        self.assertEqual(s.next_chunk()[0], 1)
        await s.apply({"genre": "Ibiza Sunrise Trance"})
        self.assertEqual([s.next_chunk()[0] for _ in range(3)], [1, 1, 2])
        s.queue.append(song(4, s.rev))
        self.assertEqual([s.next_chunk()[0] for _ in range(3)], [2, 2, 4])

    async def test_bulletin_requires_two_tracks_and_waits_for_boundary(self):
        s = Station()
        s.on = True
        s.queue = [song(1), song(2)]
        s.next_chunk()
        s.make_news = AsyncMock()
        s.schedule_news()
        self.assertIsNone(s.news_task)
        s.queue.append(song(3))
        s.schedule_news()
        s.schedule_news()
        await s.news_task
        s.make_news.assert_awaited_once()
        s.bulletin = song(9)
        s.bulletin.bulletin = True
        self.assertEqual([s.next_chunk()[0] for _ in range(3)], [1, 1, 9])
        s.schedule_news()
        s.advance()
        s.queue.append(song(4))
        s.schedule_news()
        await asyncio.sleep(0)
        s.make_news.assert_awaited_once()
        s.advance()
        s.queue.append(song(5))
        s.schedule_news()
        await s.news_task
        self.assertEqual(s.make_news.await_count, 2)
