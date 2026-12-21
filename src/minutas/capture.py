"""The recorder unit's program: runs the GStreamer pipeline its arguments describe, as
gst-launch-1.0 -e would, and pauses and resumes it when the recorder signals it.

A paused pipeline captures nothing and its running time stands still, so a pause leaves no gap
in the tracks; both sources pause together, so the tracks stay aligned.

It also tells the recording when neither track has been heard over its noise floor for as long
as the settings' silence reminder, counted in the pipeline's running time, which a pause starts
again.
"""

import signal
import sys
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import gi

gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst  # noqa: E402 - after the version is chosen

from minutas import recorder, settings, store  # noqa: E402

# The measure is the level element's "rms" or "peak", in dB below full scale.
SILENCE_MEASURE = "rms"
# Longer than anyone speaks without a breath, so the floor stays under speech; a room that grows
# louder, a fan switched on, is heard for at most this long, and then is the floor.
FLOOR_READINGS = 120


@dataclass(frozen=True)
class Ear:
    """How a track tells what it hears from its room: a second is loud when its level is over
    the track's noise floor, the lowest level of its last FLOOR_READINGS seconds, by the margin,
    and the track is heard once that many of its last seconds were loud."""

    margin_db: int
    seconds: int
    of: int


# By what the recorder hears each track as. Each is the measurements' (tests/test_capture.py
# keeps them), which hold on the maintainer's recordings with no reminder while anyone spoke.
EARS = {
    # Its soft speech reaches only 20 dB over the room, and a second at a time.
    recorder.MIC: Ear(margin_db=18, seconds=1, of=1),
    # Its canceller takes the room far below the plain mic's, while speech stays as loud: soft
    # speech is 30 dB and more over it, two seconds in three, while keystrokes and the room's
    # own sounds rise up to 30 dB over it, and seldom two seconds running.
    recorder.ECHO_CANCELLED_MIC: Ear(margin_db=30, seconds=2, of=3),
    # Digital silence when nothing plays. A notification the computer plays lasts up to two
    # seconds; speech on the call goes on.
    recorder.CALL: Ear(margin_db=18, seconds=3, of=4),
}


class Hearing:
    """Since when, in the pipeline's running time, neither track has been heard."""

    def __init__(self) -> None:
        self.levels: dict[str, deque[float]] = {}
        self.loud: dict[str, deque[bool]] = {}
        self.since: int | None = None
        # How much of each track's audio the silence holds: a laptop that sleeps captures
        # nothing, while the running time can go on.
        self.quiet_audio: dict[str, int] = {}

    def reading(self, track: str, start: int, end: int, level: float) -> int | None:
        """Takes a track's level from start to end; returns how long neither track has been
        heard by its end, or None when this one was. A recording's loud first second sets no
        floor: the quieter seconds after it do."""
        ear = EARS[track]
        recent = self.levels.setdefault(track, deque(maxlen=FLOOR_READINGS))
        recent.append(level)
        loud = self.loud.setdefault(track, deque(maxlen=ear.of))
        loud.append(level > min(recent) + ear.margin_db)
        if sum(loud) >= ear.seconds:
            # Whatever the other track said of the same second, silence starts after it.
            self.since = end
            self.quiet_audio.clear()
            return None
        if self.since is None:
            self.since = start
        self.quiet_audio[track] = self.quiet_audio.get(track, 0) + end - start
        return end - self.since

    def pause(self) -> None:
        """Nothing is heard while paused, which is no silence: it counts again from the resume.
        The room's floor stays."""
        self.since = None
        self.quiet_audio.clear()

    def silent_audio(self) -> int:
        """How much audio the silence holds on the track that holds least of it."""
        if len(self.quiet_audio) < len(self.levels):
            return 0
        return min(self.quiet_audio.values())


def local_now() -> datetime:
    return datetime.now(UTC).astimezone()


class Silence:
    """Tells the recording, in the unit's working directory, once neither track has been heard
    for as long as the settings' silence reminder, and again once either is."""

    def __init__(self, now: Callable[[], datetime]) -> None:
        self.now = now
        self.recording_id = Path.cwd().name
        self.hearing = Hearing()
        self.said = False

    def heard(self, _bus: Gst.Bus, message: Gst.Message) -> None:
        """Takes a track's level reading: no other element of the pipeline posts a message."""
        # The level element's own fields, which it always sets: a dB value for each channel.
        reading = cast("Gst.Structure", message.get_structure())
        start = cast("int", reading.get_value("running-time"))
        end = start + cast("int", reading.get_value("duration"))
        level = max(cast("list[float]", reading.get_value(SILENCE_MEASURE)))
        track = cast("str", message.src.get_name())
        quiet = self.hearing.reading(track, start, end, level)
        if quiet is None:
            if self.said:
                self.said = False
                store.mark_heard(self.recording_id)
                store.write_status()
            return
        if self.said:
            return
        minutes = settings.silence_reminder_minutes()
        if minutes is None or quiet < minutes * 60 * Gst.SECOND:
            return
        # Before the write, so a recording that can't be written to fails once a silence, not
        # once a second.
        self.said = True
        # A silence never spans a pause, so it began as long ago as it has lasted.
        store.mark_silent(self.recording_id, self.now() - timedelta(microseconds=quiet // 1000))
        store.write_status()

    def stopped(self) -> None:
        """Tells the recording how much of its audio is the silence it ended in, once that was
        said: the worker cuts it off."""
        if not self.said:
            return
        seconds = self.hearing.silent_audio() // Gst.SECOND
        try:
            store.mark_ended_silent(self.recording_id, seconds)
        except (OSError, ValueError) as error:
            # To the unit's journal: the recording keeps its silence.
            sys.stderr.write(f"{error!r}\n")

    def paused(self) -> None:
        # The store forgets the silence it was told of when it marks the pause.
        self.hearing.pause()
        self.said = False


def run(pipeline: Gst.Pipeline, now: Callable[[], datetime] = local_now) -> int:
    """Records until the pipeline ends, which SIGINT asks of it; 1 when it failed instead.

    now: the time of day, which the silence is said in.
    """
    loop = GLib.MainLoop()
    errors: list[str] = []
    silence = Silence(now)

    def set_state(state: Gst.State) -> bool:
        pipeline.set_state(state)
        return GLib.SOURCE_CONTINUE

    def pause() -> bool:
        silence.paused()
        return set_state(Gst.State.PAUSED)

    def finish() -> bool:
        # A buffer that reached a sink as the pipeline paused waits there, holding the stream lock
        # end-of-stream takes, until the sink plays; the sources stay paused.
        pipeline.iterate_sinks().foreach(lambda sink: sink.set_state(Gst.State.PLAYING))
        # End-of-stream closes both files properly.
        pipeline.send_event(Gst.Event.new_eos())
        # A paused pipeline passes it on only once it plays; its sources end before they capture.
        return set_state(Gst.State.PLAYING)

    def failed(_bus: Gst.Bus, message: Gst.Message) -> None:
        error, debug = message.parse_error()
        errors.append(error.message)
        # To the unit's journal.
        sys.stderr.write(f"{error.message}\n{debug}\n")
        loop.quit()

    bus = pipeline.get_bus()
    bus.add_signal_watch()
    bus.connect("message::eos", lambda *_: loop.quit())
    bus.connect("message::error", failed)
    # An exception in it reaches the unit's journal, and the recording goes on.
    bus.connect("message::element", silence.heard)
    playing = Gst.State.PLAYING
    watches = [
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, recorder.PAUSE_SIGNAL, pause),
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, recorder.RESUME_SIGNAL, set_state, playing),
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, finish),
    ]
    pipeline.set_state(Gst.State.PLAYING)
    loop.run()
    pipeline.set_state(Gst.State.NULL)
    silence.stopped()
    for watch in watches:
        GLib.source_remove(watch)
    bus.remove_signal_watch()
    return 1 if errors else 0


def main(description: Sequence[str]) -> int:
    Gst.init(None)
    try:
        # More than one element makes a pipeline, and the recorder's has many.
        pipeline = cast("Gst.Pipeline", Gst.parse_launchv(list(description)))
    except GLib.Error as error:
        sys.stderr.write(f"{error.message}\n")
        return 1
    return run(pipeline)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
