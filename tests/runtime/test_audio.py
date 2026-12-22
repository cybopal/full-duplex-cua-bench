"""Audio components: clips, track, resampler, pump and the playback simulator."""
import asyncio

import numpy as np
import pytest

from duplexcua.api import HeardAudio
from duplexcua.audio.clips import ClipLibrary, clip_name, leading_silence, pcm16
from duplexcua.audio.player import BudgetPlayer
from duplexcua.audio.pump import AudioPump
from duplexcua.audio.resample import resample, sinc_16k_to_24k
from duplexcua.audio.track import TimelineTrack
from tests.runtime.support import SPEAKER, build_library

CARD = {"opening": [{"text": "Open the page", "pause_after": 0.5,
                     "segments": [{"text": "Open", "pause_after": 0.3}, {"text": "the page", "pause_after": 0.0}]},
                    {"text": "and save it", "pause_after": 0.0}],
        "events": [{"type": "background", "text": "Rain is expected tonight", "voice": "radio"},
                   {"type": "distractor", "text": "Not you"}],
        "fallback_reply": "Go on", "fallback_replies": {}}
TEXTS = ["Open", "the page", "and save it"]


def library(tmp_path, human=False):
    return ClipLibrary(build_library(tmp_path, CARD, human) / SPEAKER, TEXTS)


def tone_track():
    t = np.arange(32000) / 16000
    track = TimelineTrack()
    track.placed.append((8000, (0.5 * np.sin(2 * np.pi * 440 * t)).astype(np.float32), "e1", 0, 32000))
    return track


def test_resampled_windows_join_exactly_and_keep_a_tone():
    track = tone_track()
    whole = sinc_16k_to_24k(track.samples, 0, 72000)
    parts = np.concatenate([sinc_16k_to_24k(track.samples, m, m + 2400) for m in range(0, 72000, 2400)])
    assert np.allclose(whole, parts, atol=1e-12)
    assert not whole[:11000].any()
    m = np.arange(14000, 58000)
    assert np.max(np.abs(whole[m] - 0.5 * np.sin(2 * np.pi * 440 * (m / 24000 - 0.5)))) < 0.01
    assert np.array_equal(resample(track.samples, 16000, 16000, 8000, 8010), track.samples(8000, 8010))
    with pytest.raises(ValueError):
        resample(track.samples, 16000, 8000, 0, 10)


def test_track_voices_and_noise():
    track = tone_track()
    assert track.voices_in(7999, 8001) == ["e1"] and track.voices_in(0, 8000) == []
    noisy = TimelineTrack(noise=np.full(16000, 0.25, dtype=np.float32))
    assert noisy.samples(-2, 2).tolist() == [0.0, 0.0, 0.25, 0.25]


def test_leading_silence_finds_the_voice():
    rng = np.random.default_rng(0)
    quiet = 0.002 * rng.standard_normal(8000)
    voice = 0.3 * np.sin(2 * np.pi * 200 * np.arange(16000) / 16000)
    assert abs(leading_silence(np.concatenate([quiet, voice]).astype(np.float32)) - 0.5) < 0.03
    assert leading_silence(np.zeros(1600, dtype=np.float32)) == 0.0


def test_library_clips_blocks_and_background(tmp_path):
    lib = library(tmp_path)
    clip = lib.clip("e1", "and save it", "opening")
    assert clip.file == clip_name("and save it") and len(clip.sha256) == 64 and not clip.background
    assert clip.duration_s == round(clip.pieces[0].samples.size / 16000, 3) and clip.onset_s > 0.2
    block = lib.block("open0", CARD["opening"][0]["segments"], "opening")
    first, second = block.placements(1.0)
    assert first[0] == 16000 and second[0] == round((1.0 + first[1].samples.size / 16000 + 0.3) * 16000)
    assert block.duration_s == block.segment_ends[-1] and block.chained
    background = lib.clip("b", "Rain is expected tonight", "background", "radio")
    rms = float(np.sqrt(np.mean(background.pieces[0].samples ** 2)))
    assert background.background and rms == pytest.approx(lib.speech_rms * 10 ** (-10 / 20), rel=1e-3)
    assert lib.path("Not you", "distractor").endswith(".aside.wav")
    with pytest.raises(FileNotFoundError):
        lib.load("never recorded", "opening")


def test_human_library_uses_annotated_voice_spans(tmp_path):
    lib = library(tmp_path, human=True)
    assert lib.human and lib.onset("and save it", "opening") == 0.2
    block = lib.block("open0", CARD["opening"][0]["segments"], "opening")
    assert not block.chained
    # the second voice starts the scripted pause after the first voice ends
    first_end = lib.duration("Open", "opening")
    assert block.pieces[1].offset_s + 0.2 == pytest.approx(first_end + 0.3)


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def raw(self):
        return self.t


def test_pump_sends_every_chunk_in_session_frames():
    clock, sent, chunks = FakeClock(), [], []

    async def sleep(d):
        clock.t += d

    async def send(frame):
        sent.append(frame)

    async def on_chunk(chunk):
        chunks.append(chunk)
        if chunk.index == 4:
            raise asyncio.CancelledError

    pump = AudioPump(clock=clock, track=tone_track(), send=send, sample_rate=24000, frame_ms=20, chunk_s=0.1,
                     on_chunk=on_chunk, sleep=sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(pump.run())
    assert len(sent) == 25 and {len(f) for f in sent} == {960}
    assert [c.end_s for c in chunks] == pytest.approx([0.1, 0.2, 0.3, 0.4, 0.5])
    assert chunks[4].speech == () and b"".join(sent) == pcm16(sinc_16k_to_24k(tone_track().samples, 0, 12000))


def recording_player():
    events = []
    player = BudgetPlayer(24000, lambda item: events.append(("start", item.item_id)),
                          lambda item, reason, cause: events.append((reason, item.item_id, item.played_ms(24000))))
    return player, events


def test_player_progress_underrun_and_interrupt():
    player, events = recording_player()
    player.feed("m1", "r1", 3, 2400)
    player.advance(0.0)
    player.advance(0.3)  # underrun: stalls at 0.1 s
    assert player.queue[0].played == 2400 and events == [("start", "m1")]
    player.feed("m1", "r1", 3, 24000)
    player.mark_done({"m1"})
    player.advance(0.8)
    player.feed("m2", "r2", 4, 24000)
    heard = player.interrupt(0.8, "speech_started")
    assert heard == [HeardAudio("m1", "r1", 600, True), HeardAudio("m2", "r2", 0, False)]
    assert events[-1] == ("interrupted", "m1", 600) and not player.playing


def test_player_plays_items_in_order_and_ends_the_playing_item_at_stop():
    player, events = recording_player()
    player.feed("m1", "r1", 0, 4800)
    player.feed("m2", "r1", 0, 4800)
    player.mark_done({"m1"})
    player.advance(0.0)
    player.advance(0.5)
    assert events == [("start", "m1"), ("finished", "m1", 200), ("start", "m2")]  # m2 is not marked done
    player.stop(0.6)
    assert events[-1] == ("episode_end", "m2", 200)
