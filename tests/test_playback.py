import threading

from conftest import played, wait_for

from ks_agent_narrator import bus
from ks_agent_narrator.engines.base import TagSupport
from ks_agent_narrator.tags import prepare as apply_tags
from ks_agent_narrator.engines.base import PCM, AudioStream
from ks_agent_narrator.playback import Line, Speaker, player_command
from ks_agent_narrator.session import Session


def _line(s, text, final=False):
    return Line(bus.enqueue(s.id, s.name, s.engine.name, final=final), text, s.engine, s.voice, s.settings)


def test_speaker_plays_in_order(iso):
    s = Session.create()
    sp = Speaker()
    for text in ("one", "two", "three"):
        sp.submit(_line(s, text))
    assert sp.drain(15)
    assert [p.split("|", 1)[1] for p in played(iso)] == ["one", "two", "three"]
    assert sp.failures() == []


def test_failures_are_kept_for_the_next_call(iso, monkeypatch):
    s = Session.create()
    sp = Speaker()
    sp.submit(_line(s, "please FAIL now"))
    assert sp.drain(10)
    failures = sp.failures()
    assert len(failures) == 1 and "fake engine refused" in failures[0] and "please FAIL now" in failures[0]
    assert sp.failures() == []  # reported once

    monkeypatch.setenv("FAKE_PLAYER_EXIT", "3")
    sp.submit(_line(s, "no device"))
    assert sp.drain(10)
    assert "exited with code 3" in sp.failures()[0]


def test_stop_cuts_a_line_off(iso):
    s = Session.create()
    sp = Speaker()
    sp.submit(_line(s, "SLOW " * 20))
    wait_for(lambda: any(e.data.get("player_pid") for e in bus.live_entries()))
    bus.stop_all()
    assert sp.drain(10)
    assert played(iso) == []  # the player was ended before it finished
    assert sp.failures() == []  # a stop isn't a failure


def test_tag_handling():
    assert apply_tags("[sighs] Fine.", TagSupport("passthrough")) == "[sighs] Fine."
    assert apply_tags("[sighs] Fine. [laughs softly] Done.", TagSupport("strip")) == "Fine. Done."


def test_player_commands():
    mp3 = AudioStream("mp3", iter(()))
    pcm = AudioStream(PCM, iter(()), sample_rate=24000, channels=1)
    assert player_command(["/opt/homebrew/bin/mpv"], mp3, -1.5)[-2:] == ["--af=lavfi=[volume=-1.5dB]", "-"]
    assert "--demuxer=rawaudio" not in player_command(["mpv"], mp3)
    assert player_command(["ffplay"], mp3)[-2:] == ["-i", "pipe:0"]
    assert player_command(["my-player", "--x"], mp3) == ["my-player", "--x"]
    cmd = player_command(["mpv"], pcm)
    assert {"--demuxer=rawaudio", "--demuxer-rawaudio-rate=24000", "--demuxer-rawaudio-channels=mono"} <= set(cmd)
    assert player_command(["ffplay"], pcm)[-8:] == ["-f", "s16le", "-ar", "24000", "-ch_layout", "mono", "-i", "pipe:0"]


def test_concurrent_speakers_take_turns(iso, monkeypatch):
    monkeypatch.setenv("FAKE_PLAYER_DELAY", "0.3")
    a, b = Session.create(name="agent a"), Session.create(name="agent b")
    sa, sb = Speaker(), Speaker()
    sa.submit(_line(a, "a1"))
    sb.submit(_line(b, "b1"))
    sa.submit(_line(a, "a2"))
    threads = [threading.Thread(target=x.drain, args=(20,)) for x in (sa, sb)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    import json
    rows = [json.loads(l) for l in (iso / "played.jsonl").read_text().splitlines()]
    texts = [r["played"].split("|", 1)[1] for r in rows]
    assert texts[0] == "a1" and texts[1].endswith("b1") and "agent b" in texts[1].lower()
    for prev, nxt in zip(rows, rows[1:]):
        assert nxt["start"] >= prev["end"] - 0.01  # never overlapping playback
