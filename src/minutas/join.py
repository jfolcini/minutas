"""The transcription worker's joiner: in the recording's folder it runs in, joins what each track
recorded after Continue onto the track, as one Opus stream encoded as the recorder encodes; then
it cuts the silence a forgotten recording ended in off the tracks.

Every joined or cut file is written beside its track and checked first: it decodes, and it plays
for as long as it should. Only then does each take its track's place and the part go, so a join
or a cut that fails, or is killed, loses nothing.
"""

import os
import sys
from pathlib import Path
from typing import cast

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402 - after the version is chosen

from minutas import recorder, store  # noqa: E402

# concat starts each source after the first at time zero again, where the Ogg muxer drops it as
# late; identity lays them end to end on one timeline.
END_TO_END = ["concat", "name=joined", "!", "identity", "single-segment=true"]
# A few of Opus's 20 ms frames: the encoder rounds neither part by more.
TOLERANCE = Gst.SECOND // 10
# 10 ms of silence at the tracks' 16 kHz, repeated for as long as it takes.
SILENCE = ["audiotestsrc", "wave=silence", "samplesperbuffer=160"]
SILENCE_BUFFER = Gst.SECOND // 100
# Of the silence a recording ended in, what stays on the tracks: the stop is timed by the clock,
# a few seconds after the recorder last wrote, and a word or two can fall short of being heard.
KEPT_SILENCE_SECONDS = 30
# Each track cut short, while the joiner writes and checks it.
CUT = ("mic.cut.opus", "call.cut.opus")


class JoinError(Exception):
    pass


def play(description: list[str], end: int | None = None) -> int:
    """Runs the pipeline to its end, or to end, in nanoseconds; returns how long what reached its
    sink plays for."""
    pipeline = cast("Gst.Pipeline", Gst.parse_launchv(description))
    if end is not None:
        pipeline.set_state(Gst.State.PAUSED)
        # A seek is taken only once the pipeline has prerolled.
        pipeline.get_state(Gst.CLOCK_TIME_NONE)
        flags = Gst.SeekFlags.FLUSH | Gst.SeekFlags.ACCURATE
        pipeline.seek(1.0, Gst.Format.TIME, flags, Gst.SeekType.SET, 0, Gst.SeekType.SET, end)
    pipeline.set_state(Gst.State.PLAYING)
    ended = cast(
        "Gst.Message",
        pipeline.get_bus().timed_pop_filtered(
            Gst.CLOCK_TIME_NONE, Gst.MessageType.EOS | Gst.MessageType.ERROR
        ),
    )
    _, position = pipeline.query_position(Gst.Format.TIME)
    pipeline.set_state(Gst.State.NULL)
    if ended.type == Gst.MessageType.ERROR:
        error, debug = ended.parse_error()
        # To the run's log.
        sys.stderr.write(f"{error.message}\n{debug}\n")
        raise JoinError(error.message.rstrip("."))
    return position


def decoded(name: str) -> list[str]:
    source = ["filesrc", f"location={name}", "!", "oggdemux", "!", "opusdec"]
    return [*source, "!", recorder.CAPTURE_CAPS]


def length(name: str) -> int:
    """How long the file plays for, decoding all of it; 0 when none of it decodes."""
    try:
        return play([*decoded(name), "!", "fakesink"])
    except JoinError:
        return 0


def join(track: str, part: str, whole: str, before: int, start: int) -> bool:
    """Writes into whole, as one stream, the track, which plays for before, silence until start
    and then the part, and checks it; False, writing nothing, when none of the part decodes."""
    after = length(part)
    if not after:
        return False
    # concat would fail on a track none of which decodes: silence takes its place.
    sources = [decoded(track)] if before else []
    silence_buffers = round((start - before) / SILENCE_BUFFER)
    if silence_buffers:
        sources.append([*SILENCE, f"num-buffers={silence_buffers}", "!", recorder.CAPTURE_CAPS])
    sources.append(decoded(part))
    linked = [word for source in sources for word in (*source, "!", "joined.")]
    play([*recorder.track_branch(END_TO_END, whole), *linked])
    check(whole, start + after, "joined", "its parts")
    return True


def check(whole: str, expected: int, made: str, what: str) -> None:
    """Raises JoinError unless whole, the file made, plays for as long as what went into it,
    expected, and puts it on the disk."""
    lasts = length(whole)
    if abs(lasts - expected) > TOLERANCE:
        reason = (
            f"the {made} file plays for {lasts / Gst.SECOND:.1f} s, "
            f"{what} for {expected / Gst.SECOND:.1f} s"
        )
        raise JoinError(reason)
    with Path(whole).open("rb") as written:
        # A rename that reaches the disk before the data leaves a cut track after a power cut.
        os.fsync(written.fileno())


def join_parts() -> int:
    lengths = [length(track) for track in store.TRACKS]
    # The parts started together, so each goes on where the longer track ends: a recorder that
    # died wrote neither track's last page, and one can end before the other.
    start = max(lengths)
    joined: list[tuple[str, str]] = []
    kept: list[str] = []
    for track, part, whole, before in zip(
        store.TRACKS, store.PARTS, store.JOINED, lengths, strict=True
    ):
        if not store.has_audio(Path(part)):
            continue
        try:
            decodes = join(track, part, whole, before, start)
        except JoinError as error:
            for name in store.JOINED:
                Path(name).unlink(missing_ok=True)
            sys.stderr.write(
                f"Could not join what was recorded after Continue onto {track}: {error}. "
                "Both are kept in the recording's folder.\n"
            )
            return 1
        if decodes:
            joined.append((whole, track))
        else:
            # Never deleted, whatever a decoder makes of it: a recording is never lost.
            kept.append(part)
            sys.stderr.write(
                f"None of {part} decodes: {track} is transcribed without it, "
                "and it is kept in the recording's folder.\n"
            )
    for whole, track in joined:
        Path(whole).replace(track)
    # Each part joined is on its track now, and one left beside it would be joined onto it again;
    # a part that holds no audio goes too, as does what a join that was cancelled had written.
    for name in (*store.PARTS, *store.JOINED):
        if name not in kept:
            Path(name).unlink(missing_ok=True)
    return 0


def cut_silence() -> None:
    """Cuts the silence the recording was still in when it stopped off both tracks, all but
    KEPT_SILENCE_SECONDS of it. One that can't be cut stays, and is cut on the next try."""
    recording_id = Path.cwd().name
    silent_for = store.load_recording(recording_id).get("silent_for")
    # A part kept beside its track holds the recording's end, which the track does not.
    if silent_for is None or any(store.has_audio(Path(part)) for part in store.PARTS):
        return
    # At least the silence reminder's minute, so more than is kept.
    seconds = silent_for - KEPT_SILENCE_SECONDS
    lengths = [length(track) for track in store.TRACKS]
    # The tracks end together, the shorter one first only when a recorder died.
    end = max(lengths) - seconds * Gst.SECOND
    cut: list[tuple[str, str]] = []
    try:
        for track, whole, before in zip(store.TRACKS, CUT, lengths, strict=True):
            if before > end:
                play(recorder.track_branch(decoded(track), whole), end)
                check(whole, end, "cut", "what it keeps")
                cut.append((whole, track))
    except JoinError as error:
        for name in CUT:
            Path(name).unlink(missing_ok=True)
        sys.stderr.write(f"Could not cut the silence the recording ended in: {error}.\n")
        return
    # Before the tracks are cut: one cut short of its end leaves the silence, never a second cut.
    store.mark_silence_cut(recording_id, seconds)
    for whole, track in cut:
        Path(whole).replace(track)


def main() -> int:
    Gst.init(None)
    joined = join_parts()
    if joined == 0:
        cut_silence()
    return joined


if __name__ == "__main__":
    sys.exit(main())
