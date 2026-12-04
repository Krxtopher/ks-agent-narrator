import os
import subprocess
import sys
import threading
import time

from ks_agent_narrator import bus


def test_entries_keep_order_and_turns_release(iso):
    a = bus.enqueue("s1", "the docs agent", "fake")
    b = bus.enqueue("s1", None, "fake")
    assert [e.id for e in bus.live_entries()] == [a, b]
    assert bus.live_entries()[1].data["name"] == "the docs agent"  # remembered from the session
    with bus.turn(a) as t:
        assert not t.skip and t.intro is None
    assert [e.id for e in bus.live_entries()] == [b]


def test_intro_only_when_waiting_behind_another_session(iso):
    first = bus.enqueue("s1", "the docs agent", "fake")
    second = bus.enqueue("s2", "the billing agent", "fake")
    got = {}

    def wait_second():
        with bus.turn(second) as t:
            got["intro"] = t.intro

    with bus.turn(first) as t:
        assert t.intro is None
        waiter = threading.Thread(target=wait_second)
        waiter.start()
        time.sleep(0.3)  # the second line is now waiting behind the first
    waiter.join(5)
    assert got["intro"] and "billing agent" in got["intro"].lower()
    # Plays straight away next time: no introduction.
    third = bus.enqueue("s2", None, "fake")
    with bus.turn(third) as t:
        assert t.intro is None


def test_stale_lines_drop_but_final_lines_play(iso, monkeypatch):
    stale = bus.enqueue("s1", "x", "fake")
    final = bus.enqueue("s1", "x", "fake", final=True)
    monkeypatch.setattr(bus, "STALE_AFTER", -1)
    with bus.turn(stale) as t:
        assert t.skip
    with bus.turn(final) as t:
        assert not t.skip


def test_dead_owner_is_pruned(iso):
    entry = bus.enqueue("s1", "x", "fake")
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    bus.set_owner(entry, dead.pid)
    assert bus.live_entries() == []


def test_stop_all_ends_players_not_owners(iso):
    entry = bus.enqueue("s1", "x", "fake")
    player = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        assert bus.set_player(entry, player.pid)
        assert bus.stop_all() == 1
        assert player.wait(timeout=5) != 0
        assert not bus.exists(entry)
        assert bus.pid_alive(os.getpid())  # we own the entry and are still here
    finally:
        player.kill()


def test_active_sessions_expire(iso, monkeypatch):
    bus.touch_session("s1", name="a", engine="fake", voice_id="v1")
    bus.touch_session("s2", name="b", engine="fake")
    assert {s["session"] for s in bus.active_sessions(exclude="s2")} == {"s1"}
    monkeypatch.setattr(bus, "RECENT_WINDOW", -1)
    assert bus.active_sessions() == []


def test_bus_dir_override(iso, tmp_path, monkeypatch):
    monkeypatch.setenv("KS_AGENT_NARRATOR_BUS_DIR", str(tmp_path / "elsewhere"))
    bus.enqueue("s1", "x", "fake")
    assert list((tmp_path / "elsewhere" / "queue").glob("*.json"))
