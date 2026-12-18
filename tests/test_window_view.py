import math
from dataclasses import replace
from typing import cast

import pytest
from hypothesis import given
from hypothesis import strategies as st

from minutas import store, window_view
from minutas.window_view import (
    ActionView,
    AgaricView,
    RowView,
    SpeakerView,
    TrackView,
    UpdateView,
    UpdatingView,
    agaric,
    clean_name,
    clock,
    duration,
    folded,
    limits_warning,
    matches,
    name_entered,
    names_offered,
    names_shown,
    row,
    searched,
    trash_refusal,
    unrecorded_failure,
    update,
    updating,
)

STATUSES = ("queued", "running", "succeeded", "failed", "cancelled")


def recording(**changes: object) -> store.Recording:
    stopped = {
        "id": "2026-11-18T13-05-42",
        "started_at": "2026-11-18T13:05:42+01:00",
        "stopped_at": "2026-11-18T13:36:16+01:00",
        "incomplete": False,
        "name": "Meeting",
        "name_source": "default",
    }
    return cast("store.Recording", {**stopped, **changes})


def run(action: str, status: str, **changes: object) -> store.Run:
    ended = {
        "action": action,
        "status": status,
        "queued_at": "2026-11-18T13:36:16+01:00",
        "error": None,
        "details": None,
        "output": None,
    }
    return cast("store.Run", {**ended, **changes})


def action(result: str, label: str, **changes: object) -> ActionView:
    return replace(ActionView(result=result, label=label), **changes)


def shown(
    runs: list[store.Run],
    changes: dict[str, object] | None = None,
    *,
    tracks: tuple[str, ...] = store.TRACKS,
    running: tuple[str, ...] = (),
    missing_tools: dict[str, str] | None = None,
) -> RowView:
    return row(
        recording(**(changes or {})),
        runs,
        tracks,
        running=running,
        missing_tools=missing_tools or {},
    )


def test_a_stopped_recording_shows_its_name_its_tracks_and_what_can_run() -> None:
    assert shown([]) == RowView(
        recording_id="2026-11-18T13-05-42",
        name="Meeting",
        name_source="Default name",
        subtitle="2026-11-18 13:05 · 30 min",
        warning=False,
        tracks=(
            TrackView(key="mic.opus", title="Microphone", subtitle="", available=True),
            TrackView(key="call.opus", title="Call", subtitle="", available=True),
            TrackView(key="mixed", title="Microphone and call", subtitle="", available=True),
        ),
        delete_disabled="",
        transcribe=action("Not run yet", "Transcribe"),
        speakers=(),
        attendees=(),
        summarize=action("Not summarized", "", menu="Summarize", disabled="Transcribe first"),
        publish=action("Not published", "Publish"),
        publish_gitlab=action("Not published", "Publish…", disabled="Summarize first"),
        publish_github=action("Not published", "Publish…", disabled="Summarize first"),
    )


def test_a_transcribed_recording_lists_the_calls_speakers_and_who_they_may_be() -> None:
    view = shown(
        [run("transcribe", "succeeded", output="transcript.md")],
        {
            "attendees": ["Ana Díaz", "bob.ruiz"],
            "speakers": {"Speaker 1": "Speaker 1", "Speaker 2": "Ana Díaz", "Speaker 3": "Caro"},
        },
    )

    # In the order they first speak; one nobody named yet has no name to show.
    assert view.speakers == (
        SpeakerView(key="Speaker 1", name=""),
        SpeakerView(key="Speaker 2", name="Ana Díaz"),
        SpeakerView(key="Speaker 3", name="Caro"),
    )
    assert view.attendees == ("Ana Díaz", "bob.ruiz")


def test_a_meeting_without_a_calendar_event_has_speakers_and_no_attendees() -> None:
    view = shown([], {"speakers": {"Speaker 1": "Speaker 1"}})

    assert view.speakers == (SpeakerView(key="Speaker 1", name=""),)
    assert view.attendees == ()


def named(recording_id: str, *names: str) -> RowView:
    """A recording whose call speakers go by the names, "" for one nobody named."""
    return replace(
        shown([]),
        recording_id=recording_id,
        speakers=tuple(
            SpeakerView(key=f"Speaker {place}", name=name) for place, name in enumerate(names, 1)
        ),
    )


def test_a_speaker_is_offered_the_attendees_then_the_names_given_before_newest_first() -> None:
    older = named("2026-11-17T10-00-00", "Caro Paz", "", "Bob Ruiz")
    newer = named("2026-11-18T13-05-42", "Bob Ruiz", "Ana Díaz")

    # Each once, where it first comes: Ana is an attendee, and Bob was named last in the newer.
    assert names_offered(("Ana Díaz", "Dani Gil"), [older, newer]) == (
        "Ana Díaz",
        "Dani Gil",
        "Bob Ruiz",
        "Caro Paz",
    )


def test_a_speaker_of_a_meeting_without_attendees_or_names_is_offered_none() -> None:
    assert names_offered((), [named("2026-11-18T13-05-42", "", "")]) == ()


@given(
    st.lists(st.text(max_size=4)),
    st.lists(st.lists(st.text(max_size=4), max_size=4), max_size=4),
)
def test_every_name_is_offered_once_with_the_attendees_first(
    attendees: list[str], given_names: list[list[str]]
) -> None:
    views = [
        named(f"2026-11-{day:02}T10-00-00", *names) for day, names in enumerate(given_names, 1)
    ]

    offered = names_offered(attendees, views)

    assert len(offered) == len(set(offered))
    assert offered[: len(set(attendees))] == tuple(dict.fromkeys(attendees))
    assert set(offered) == {*attendees, *(name for names in given_names for name in names if name)}


OFFERED = ("Ana Díaz", "bob_ruiz", "José Pérez")


@pytest.mark.parametrize(
    ("typed", "names", "new"),
    [
        ("", OFFERED, None),
        ("  ", OFFERED, None),
        ("jose", ("José Pérez",), "jose"),
        ("PÉREZ jo", ("José Pérez",), "PÉREZ jo"),
        ("  Caro\tPaz ", (), "Caro Paz"),
        # One of them, whatever its case and accents, is no new name.
        ("ana diaz", ("Ana Díaz",), None),
        ("Ana Díaz", ("Ana Díaz",), None),
    ],
)
def test_typing_narrows_the_names_and_offers_one_that_is_new(
    typed: str, names: tuple[str, ...], new: str | None
) -> None:
    assert names_shown(typed, OFFERED) == (names, new)


@pytest.mark.parametrize(
    ("typed", "name"),
    [
        ("bob", "bob_ruiz"),
        ("a", "Ana Díaz"),
        ("  Caro\tPaz ", "Caro Paz"),
        ("ana diaz", "Ana Díaz"),
        ("", None),
        (" \n", None),
    ],
)
def test_enter_gives_the_first_name_shown_else_the_new_one(typed: str, name: str | None) -> None:
    assert name_entered(typed, OFFERED) == name


@given(st.text(), st.lists(st.text()))
def test_enter_gives_a_name_on_offer_or_the_one_typed(typed: str, offered: list[str]) -> None:
    name = name_entered(typed, offered)

    if clean_name(typed) is None:
        assert name is None
    else:
        assert name in {*offered, clean_name(typed)}


def test_a_typed_name_says_so() -> None:
    view = shown([], {"name": "Weekly sync", "name_source": "typed"})

    assert (view.name, view.name_source) == ("Weekly sync", "Typed name")


def test_a_name_from_the_calendar_says_so() -> None:
    view = shown([], {"name": "Weekly sync", "name_source": "calendar"})

    assert (view.name, view.name_source) == ("Weekly sync", "From the calendar event")


def test_a_name_from_the_summary_says_so() -> None:
    view = shown([], {"name": "Release plan", "name_source": "summary"})

    assert (view.name, view.name_source) == ("Release plan", "Proposed by the summary")


def test_a_recording_in_progress_offers_nothing_but_its_name() -> None:
    view = shown([], {"stopped_at": None})

    assert view.subtitle == "2026-11-18 13:05 · Recording"
    assert view.tracks == (
        TrackView(key="mic.opus", title="Microphone", subtitle="Recording", available=False),
        TrackView(key="call.opus", title="Call", subtitle="Recording", available=False),
        TrackView(key="mixed", title="Microphone and call", subtitle="Recording", available=False),
    )
    assert view.delete_disabled == "Still recording"
    assert view.transcribe == action(
        "Starts when the recording stops", "Transcribe", disabled="Still recording"
    )
    assert view.summarize == action(
        "Not summarized", "", menu="Summarize", disabled="Still recording"
    )
    assert view.publish == action("Not published", "Publish", disabled="Still recording")
    assert view.publish_gitlab == action("Not published", "Publish…", disabled="Still recording")
    assert view.publish_github == action("Not published", "Publish…", disabled="Still recording")


@pytest.mark.parametrize(
    ("changes", "runs", "subtitle"),
    [
        ({"incomplete": True}, [], "2026-11-18 13:05 · 30 min · Incomplete"),
        ({}, [run("transcribe", "queued")], "2026-11-18 13:05 · 30 min · Waiting to transcribe"),
        ({}, [run("transcribe", "running")], "2026-11-18 13:05 · 30 min · Transcribing"),
        ({}, [run("transcribe", "succeeded")], "2026-11-18 13:05 · 30 min"),
        (
            {"incomplete": True},
            [run("transcribe", "running")],
            "2026-11-18 13:05 · 30 min · Incomplete · Transcribing",
        ),
        # The time is the recording's own, whatever zone the window runs in.
        (
            {"started_at": "2026-11-18T23:59:00-03:00", "stopped_at": "2026-11-19T00:00:05-03:00"},
            [],
            "2026-11-18 23:59 · 1 min",
        ),
        # A recording lasts as long as it was not paused.
        ({"paused_seconds": 600}, [], "2026-11-18 13:05 · 20 min"),
        (
            {"stopped_at": None, "paused_at": "2026-11-18T13:20:00+01:00"},
            [],
            "2026-11-18 13:05 · Recording · Paused",
        ),
        ({"stopped_at": None, "paused_seconds": 600}, [], "2026-11-18 13:05 · Recording"),
        # Echo cancellation that was asked for and did not start shows, during and after: the
        # mic track then holds the call too. One that did, as one never asked for, needs no word.
        (
            {"stopped_at": None, "echo_cancelled": False},
            [],
            "2026-11-18 13:05 · Recording · No echo cancellation",
        ),
        (
            {"incomplete": True, "echo_cancelled": False},
            [run("transcribe", "queued")],
            "2026-11-18 13:05 · 30 min · No echo cancellation · Incomplete · Waiting to transcribe",
        ),
        ({"echo_cancelled": True}, [], "2026-11-18 13:05 · 30 min"),
    ],
)
def test_the_subtitle_says_when_how_long_and_what_is_going_on(
    changes: dict[str, object], runs: list[store.Run], subtitle: str
) -> None:
    assert shown(runs, changes).subtitle == subtitle


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (0, "0 s"),
        (59, "59 s"),
        (60, "1 min"),
        (1834, "30 min"),
        (3599, "59 min"),
        (3600, "1 h 00 min"),
        (3900, "1 h 05 min"),
        (36000, "10 h 00 min"),
    ],
)
def test_duration_reads_in_seconds_minutes_or_hours(seconds: int, text: str) -> None:
    assert duration(seconds) == text


@given(st.integers(min_value=0, max_value=100 * 3600))
def test_duration_never_overstates_and_is_exact_to_its_unit(seconds: int) -> None:
    number = {"s": 1, "min": 60, "h": 3600}
    words = duration(seconds).split()
    said = sum(
        int(count) * number[unit] for count, unit in zip(words[::2], words[1::2], strict=True)
    )

    assert said <= seconds < said + (1 if seconds < 60 else 60)


@pytest.mark.parametrize(
    ("runs", "expected"),
    [
        (
            [run("transcribe", "queued")],
            action("Queued", "Cancel", cancels=0),
        ),
        (
            [run("transcribe", "failed", error="interrupted"), run("transcribe", "running")],
            action("Running", "Cancel", cancels=1, progress=0.0),
        ),
        # A run from before runs said how long they took.
        (
            [run("transcribe", "succeeded", details="run-0.log", output="transcript.md")],
            action("Succeeded", "Run again", output="transcript.md"),
        ),
        (
            [
                run(
                    "transcribe",
                    "succeeded",
                    details="run-0.log",
                    output="transcript.md",
                    took_seconds=372,
                    model="Cohere Transcribe 2",
                )
            ],
            action(
                "Succeeded in 6 min with Cohere Transcribe 2", "Run again", output="transcript.md"
            ),
        ),
        (
            [run("transcribe", "failed", error="Out of memory", details="run-0.log")],
            action("Failed: Out of memory", "Retry", failed=True, details="run-0.log"),
        ),
        (
            [run("transcribe", "failed", error="Speech environment not found; run install.sh")],
            action("Failed: Speech environment not found; run install.sh", "Retry", failed=True),
        ),
        (
            [run("transcribe", "cancelled", details="run-0.log")],
            action("Cancelled", "Retry"),
        ),
        # The transcript of an earlier success is still there after a run that did not make one.
        (
            [
                run("transcribe", "succeeded", output="transcript.md"),
                run("publish_agaric", "succeeded", output="agaric://page/01HX"),
                run("transcribe", "failed", error="interrupted", details="run-2.log"),
            ],
            action(
                "Failed: interrupted",
                "Retry",
                failed=True,
                details="run-2.log",
                output="transcript.md",
            ),
        ),
    ],
)
def test_transcribe_shows_its_last_result_and_the_next_step(
    runs: list[store.Run], expected: ActionView
) -> None:
    assert shown(runs).transcribe == expected


@pytest.mark.parametrize(
    ("progress", "result", "fraction"),
    [
        (None, "Running", 0.0),
        (
            {"phase": "finding speech on the microphone", "percent": 0},
            "Finding speech on the microphone · 0%",
            0.0,
        ),
        ({"phase": "identifying speakers", "percent": 40}, "Identifying speakers · 40%", 0.4),
        ({"phase": "transcribing", "percent": 100}, "Transcribing · 100%", 1.0),
    ],
)
def test_a_running_transcription_shows_its_phase_and_how_far_it_has_got(
    progress: store.Progress | None, result: str, fraction: float
) -> None:
    changes = {} if progress is None else {"progress": progress}

    view = shown([run("transcribe", "running", **changes)])

    assert view.transcribe == action(result, "Cancel", cancels=0, progress=fraction)
    # The collapsed row says it too, once the transcriber has said any.
    said = "Transcribing" if progress is None else result
    assert view.subtitle == f"2026-11-18 13:05 · 30 min · {said}"


def test_only_a_running_transcription_shows_progress() -> None:
    views = [
        shown([run("transcribe", status)]).transcribe.progress
        for status in ("queued", "succeeded", "failed", "cancelled")
    ]

    assert views == [None] * 4


@pytest.mark.parametrize(
    ("status", "label"),
    [(None, "Transcribe"), ("succeeded", "Run again"), ("failed", "Retry"), ("cancelled", "Retry")],
)
def test_transcribing_needs_the_audio(status: str | None, label: str) -> None:
    runs = [] if status is None else [run("transcribe", status, error="Out of memory")]

    view = shown(runs, tracks=())

    assert (view.transcribe.label, view.transcribe.disabled) == (label, "The audio was deleted")
    assert view.tracks == (
        TrackView(key="mic.opus", title="Microphone", subtitle="Deleted", available=False),
        TrackView(key="call.opus", title="Call", subtitle="Deleted", available=False),
        TrackView(key="mixed", title="Microphone and call", subtitle="Deleted", available=False),
    )
    assert view.delete_disabled == "The audio was deleted"


def test_one_track_is_enough_to_transcribe_and_to_delete() -> None:
    view = shown([], tracks=("call.opus",))

    assert view.transcribe.disabled == ""
    # The mix of what is left is that track alone, as Publish to Agaric would publish it.
    assert [(track.available, track.subtitle) for track in view.tracks] == [
        (False, "Deleted"),
        (True, ""),
        (True, ""),
    ]
    assert view.delete_disabled == ""


def test_the_speeds_on_offer_go_from_normal_to_twice() -> None:
    assert window_view.SPEEDS == (1.0, 1.25, 1.5, 1.75, 2.0)
    # The multiplication sign, not an x.
    assert window_view.SPEED_LABELS == ("1×", "1.25×", "1.5×", "1.75×", "2×")  # noqa: RUF001


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (0.0, "0:00"),
        (0.99, "0:00"),
        (5.5, "0:05"),
        (65.0, "1:05"),
        (599.0, "9:59"),
        (3599.9, "59:59"),
        (3600.0, "1:00:00"),
        (3723.0, "1:02:03"),
        (36000.0, "10:00:00"),
    ],
)
def test_a_time_in_a_recording_reads_as_a_clock(seconds: float, text: str) -> None:
    assert clock(seconds) == text


@given(st.floats(min_value=0, max_value=100 * 3600))
def test_a_clock_says_the_whole_seconds_gone(seconds: float) -> None:
    said = clock(seconds).split(":")
    fields = [int(field) for field in said]
    *hours, minutes, whole = fields

    assert sum(field * 60**place for place, field in enumerate(reversed(fields))) == int(seconds)
    # Hours only past the hour; every field after the first has two digits and stays in its unit.
    assert hours != [0]
    assert [len(field) for field in said[1:]] == [2] * (len(said) - 1)
    assert whole < 60
    assert minutes < 60 or not hours


def said(speaker: str, start: float, end: float) -> store.Segment:
    return store.Segment(start=start, end=end, speaker=speaker, text="Sí.")


def test_a_speakers_sample_is_the_start_of_their_longest_turn() -> None:
    segments = [
        said("Speaker 1", 2.0, 6.0),
        # Longer, but someone else's.
        said("Speaker 2", 7.0, 40.0),
        said("Me", 41.0, 70.0),
        said("Speaker 1", 71.0, 78.5),
        said("Speaker 1", 80.0, 83.0),
        said("Speaker 2", 90.0, 95.0),
    ]

    assert window_view.sample(segments, "Speaker 1") == (71.0, 78.5)
    # A turn longer than a sample is heard for its first ten seconds.
    assert window_view.sample(segments, "Speaker 2") == (7.0, 17.0)


def test_a_speaker_never_heard_has_no_sample() -> None:
    with pytest.raises(ValueError, match="empty"):
        window_view.sample([said("Speaker 1", 2.0, 6.0)], "Speaker 2")


@given(
    st.lists(
        st.tuples(
            st.sampled_from(["Speaker 1", "Speaker 2"]),
            st.floats(min_value=0, max_value=3600),
            st.floats(min_value=0, max_value=60),
        ),
        min_size=1,
    ).filter(lambda turns: any(speaker == "Speaker 1" for speaker, _, _ in turns))
)
def test_a_sample_is_heard_from_a_turn_none_of_theirs_outlasts(
    turns: list[tuple[str, float, float]],
) -> None:
    segments = [said(speaker, start, start + length) for speaker, start, length in turns]
    theirs = [segment for segment in segments if segment["speaker"] == "Speaker 1"]

    start, end = window_view.sample(segments, "Speaker 1")

    longest = max(segment["end"] - segment["start"] for segment in theirs)
    assert any(
        segment["start"] == start
        and segment["end"] - segment["start"] == longest
        and end == min(segment["end"], start + window_view.SAMPLE_SECONDS)
        for segment in theirs
    )


def test_a_voice_sounds_like_the_name_whose_voices_it_is_closest_to() -> None:
    named = [
        ("Ana Díaz", [1.0, 0.0, 0.0]),
        # Two meetings' worth of Caro, averaged as directions: a loud one counts no more.
        ("Caro Paz", [0.0, 10.0, 0.0]),
        ("Caro Paz", [0.0, 0.0, 1.0]),
    ]

    # Ana's at 0.6; Caro's average at 0.8 times 1/sqrt(2), about 0.57.
    assert window_view.sounds_like([0.6, 0.8, 0.0], named) == "Ana Díaz"
    # Caro's at 0.42 + 0.42 over sqrt(2), about 0.59; Ana's at 0.08.
    assert window_view.sounds_like([0.08, 0.59, 0.59], named) == "Caro Paz"


def test_a_voice_like_no_one_named_sounds_like_nobody() -> None:
    ana = [("Ana Díaz", [1.0, 0.0])]

    # At 0.486, just short of SAME_VOICE; at 0.507, just past it.
    assert window_view.sounds_like([1.0, 1.8], ana) is None
    assert window_view.sounds_like([1.0, 1.7], ana) == "Ana Díaz"
    assert window_view.sounds_like([1.0, 0.0], []) is None


VOICE = st.lists(st.floats(min_value=-1, max_value=1), min_size=3, max_size=3).filter(
    lambda voice: math.hypot(*voice) > 1e-3
)


@given(
    VOICE,
    st.floats(min_value=1e-3, max_value=1e3),
    # One voice a name: two of one name could cancel out into no direction, as real ones never do.
    st.lists(
        st.tuples(st.text().filter(lambda name: name != "Ana Díaz"), VOICE),
        unique_by=lambda pair: pair[0],
    ),
)
def test_a_voice_named_once_sounds_like_that_name_however_loud_or_whoever_else_is_named(
    voice: list[float], loudness: float, others: list[tuple[str, list[float]]]
) -> None:
    named = [("Ana Díaz", [value * loudness for value in voice])]
    heard_as = window_view.sounds_like(voice, [*named, *others])

    # Someone at least as alike may come first, but never no one.
    assert heard_as is not None
    assert heard_as in {"Ana Díaz", *(name for name, _ in others)}


@given(st.lists(st.tuples(st.sampled_from(["Ana Díaz", "Caro Paz", "Eva Sosa"]), VOICE)))
def test_every_two_named_voices_are_compared_once_as_one_person_or_two(
    named: list[tuple[str, list[float]]],
) -> None:
    same, different = window_view.voice_likeness(named)

    pairs = [(a, b) for i, (a, _) in enumerate(named) for b, _ in named[i + 1 :]]
    assert len(same) == sum(1 for a, b in pairs if a == b)
    assert len(different) == len(pairs) - len(same)
    assert all(-1.000001 <= alike <= 1.000001 for alike in [*same, *different])


@pytest.mark.parametrize("status", ["queued", "running"])
def test_the_audio_stays_while_it_is_being_transcribed(status: str) -> None:
    view = shown([run("transcribe", status)])

    assert view.delete_disabled == "Cancel the transcription first"
    assert view.transcribe.disabled == ""


@pytest.mark.parametrize(
    ("changes", "runs", "running", "refused"),
    [
        ({}, [], (), ""),
        ({}, [run("transcribe", "failed"), run("summarize", "succeeded")], (), ""),
        ({"stopped_at": None}, [], (), "Still recording"),
        ({}, [run("transcribe", "queued")], (), "Cancel the transcription first"),
        # An older run still waiting counts too: the worker takes it from the folder.
        (
            {},
            [run("transcribe", "running"), run("transcribe", "failed")],
            (),
            "Cancel the transcription first",
        ),
        ({}, [], ("summarize",), "Summarize is still running"),
        ({}, [], ("publish_agaric",), "Publish to Agaric is still running"),
        ({}, [], ("publish_gitlab",), "Publish to GitLab is still running"),
    ],
)
def test_a_recording_goes_to_the_trash_only_once_nothing_works_on_it(
    changes: dict[str, object], runs: list[store.Run], running: tuple[str, ...], refused: str
) -> None:
    assert trash_refusal(recording(**changes), runs, running) == refused
    assert shown(runs, changes, running=running).trash_disabled == refused


@pytest.mark.parametrize(
    ("runs", "expected"),
    [
        ([run("publish_agaric", "running")], action("Running", "Publish")),
        (
            [
                run(
                    "publish_agaric",
                    "succeeded",
                    output="agaric://page/01HX",
                    note="Published without the audio: its tracks were deleted",
                )
            ],
            action(
                "Succeeded · Published without the audio: its tracks were deleted",
                "Publish again",
                output="agaric://page/01HX",
            ),
        ),
        (
            [run("publish_agaric", "succeeded", output="agaric://page/01HX", note=None)],
            action("Succeeded", "Publish again", output="agaric://page/01HX"),
        ),
        (
            [run("publish_agaric", "succeeded", output="agaric://page/01HX")],
            action("Succeeded", "Publish again", output="agaric://page/01HX"),
        ),
        (
            [
                run(
                    "publish_agaric",
                    "failed",
                    error="Agaric isn't running: start it and press Retry",
                    details="run-0.log",
                )
            ],
            action(
                "Failed: Agaric isn't running: start it and press Retry",
                "Retry",
                failed=True,
                details="run-0.log",
            ),
        ),
        ([run("publish_agaric", "cancelled")], action("Cancelled", "Retry")),
        # The link is to the page of the newest success.
        (
            [
                run("publish_agaric", "succeeded", output="agaric://page/01HX"),
                run("publish_agaric", "succeeded", output="agaric://page/01HY"),
            ],
            action("Succeeded", "Publish again", output="agaric://page/01HY"),
        ),
        (
            [
                run("publish_agaric", "succeeded", output="agaric://page/01HX"),
                run("publish_agaric", "failed", error="The agent token was revoked"),
            ],
            action(
                "Failed: The agent token was revoked",
                "Retry",
                failed=True,
                output="agaric://page/01HX",
            ),
        ),
    ],
)
def test_publish_shows_its_last_result_and_the_next_step(
    runs: list[store.Run], expected: ActionView
) -> None:
    assert shown(runs).publish == expected


TRANSCRIBED = run("transcribe", "succeeded", output="transcript.md")
SUMMARIZED = run("summarize", "succeeded", output="summary.md", prompt="Summarize this meeting.")


@pytest.mark.parametrize(
    ("runs", "expected"),
    [
        ([TRANSCRIBED], action("Not summarized", "", menu="Summarize")),
        (
            [TRANSCRIBED, SUMMARIZED],
            action(
                "Succeeded",
                "",
                menu="Summarize again",
                output="summary.md",
                prompt="Summarize this meeting.",
            ),
        ),
        # Retry sends the failed run's prompt again; the menu offers another.
        (
            [
                TRANSCRIBED,
                run(
                    "summarize",
                    "failed",
                    error="Error: not logged in",
                    details="run-1.log",
                    prompt="Only the blockers.",
                ),
            ],
            action(
                "Failed: Error: not logged in",
                "Retry",
                failed=True,
                details="run-1.log",
                menu="Summarize",
                prompt="Only the blockers.",
            ),
        ),
        (
            [
                TRANSCRIBED,
                SUMMARIZED,
                run("summarize", "failed", error="interrupted", prompt="Only the blockers."),
            ],
            action(
                "Failed: interrupted",
                "Retry",
                failed=True,
                menu="Summarize again",
                output="summary.md",
                prompt="Only the blockers.",
            ),
        ),
        # Retry sends the context the failed run had too.
        (
            [
                TRANSCRIBED,
                run("summarize", "failed", error="boom", prompt="P", context=["Team", "Project"]),
            ],
            action(
                "Failed: boom",
                "Retry",
                failed=True,
                menu="Summarize",
                prompt="P",
                context=("Team", "Project"),
            ),
        ),
        # A transcription that failed after one that succeeded leaves its transcript.
        (
            [TRANSCRIBED, run("transcribe", "failed", error="Out of memory")],
            action("Not summarized", "", menu="Summarize"),
        ),
    ],
)
def test_summarize_shows_its_last_result_the_presets_menu_and_retry(
    runs: list[store.Run], expected: ActionView
) -> None:
    assert shown(runs).summarize == expected


MISSING = "devin not found: install the Devin CLI"


@pytest.mark.parametrize(
    ("runs", "expected"),
    [
        (
            [TRANSCRIBED],
            action(f"Not summarized · {MISSING}", "", menu="Summarize", disabled=MISSING),
        ),
        (
            [TRANSCRIBED, SUMMARIZED, run("summarize", "failed", error="boom", prompt="P")],
            action(
                f"Failed: boom · {MISSING}",
                "Retry",
                failed=True,
                menu="Summarize again",
                output="summary.md",
                prompt="P",
                disabled=MISSING,
            ),
        ),
        # A missing summarizer is the reason, whether or not there is a transcript yet.
        ([], action(f"Not summarized · {MISSING}", "", menu="Summarize", disabled=MISSING)),
    ],
)
def test_without_its_summarizer_summarize_says_how_to_install_it(
    runs: list[store.Run], expected: ActionView
) -> None:
    assert shown(runs, missing_tools={"summarize": MISSING}).summarize == expected


def test_still_recording_outranks_a_missing_summarizer() -> None:
    view = shown([], {"stopped_at": None}, missing_tools={"summarize": MISSING})

    assert view.summarize.disabled == "Still recording"


def test_summarizing_needs_a_transcript() -> None:
    runs = [run("transcribe", "failed", error="Out of memory")]

    assert shown(runs).summarize.disabled == "Transcribe first"


def test_while_the_window_summarizes_nothing_else_can_be_pressed() -> None:
    assert shown([TRANSCRIBED, SUMMARIZED], running=("summarize",)).summarize == action(
        "Running", "", menu="Summarize again", disabled="Summarizing", output="summary.md"
    )


def test_publishing_needs_no_audio() -> None:
    assert shown([], tracks=()).publish == action("Not published", "Publish")


TAKEN = run(
    "publish_agaric",
    "failed",
    error="Agaric already has a page named Meeting 2026-11-18",
    choice={"kind": "name_taken", "page_id": "01HXPAGE"},
)


def test_a_taken_name_asks_which_page() -> None:
    assert shown([TAKEN]).publish == action(
        "Failed: Agaric already has a page named Meeting 2026-11-18",
        "Retry",
        failed=True,
        taken_by="01HXPAGE",
        renames=True,
    )


def test_a_typed_name_agaric_refused_asks_only_for_another() -> None:
    refused = run(
        "publish_agaric",
        "failed",
        error="Agaric already has a page named Weekly sync 2026-11-18",
        choice={"kind": "rename_taken"},
    )

    assert shown([refused]).publish == action(
        "Failed: Agaric already has a page named Weekly sync 2026-11-18",
        "Retry",
        failed=True,
        renames=True,
    )


def test_a_question_the_window_does_not_know_leaves_retry() -> None:
    asked = run("publish_agaric", "failed", error="No", choice={"kind": "pick_space"})

    assert shown([asked]).publish == action("Failed: No", "Retry", failed=True)


@pytest.mark.parametrize(
    "later",
    [
        run("publish_agaric", "running"),
        run("publish_agaric", "succeeded", output="agaric://page/01HXPAGE"),
        run("publish_agaric", "failed", error="Agaric isn't running", choice=None),
    ],
)
def test_the_question_goes_with_the_run_that_asked_it(later: store.Run) -> None:
    publish = shown([TAKEN, later]).publish

    assert (publish.taken_by, publish.renames) == (None, False)


def test_while_the_window_publishes_nothing_else_can_be_pressed() -> None:
    assert shown([TAKEN], running=("publish_agaric",)).publish == action(
        "Running", "Publish", disabled="Publishing"
    )
    assert shown([run("publish_agaric", "running")], running=("publish_agaric",)).publish == action(
        "Running", "Publish", disabled="Publishing"
    )
    # The page published before can still be opened meanwhile.
    published = run("publish_agaric", "succeeded", output="agaric://page/01HX")
    assert shown([published], running=("publish_agaric",)).publish == action(
        "Running", "Publish", disabled="Publishing", output="agaric://page/01HX"
    )


ISSUE = "https://gitlab.example.com/group/project/-/issues/7"
GLAB_MISSING = "glab not found: install glab 1.91.0 or newer"


@pytest.mark.parametrize(
    ("runs", "expected"),
    [
        ([TRANSCRIBED, SUMMARIZED], action("Not published", "Publish…")),
        # A summary that failed after one that succeeded leaves its summary.
        (
            [TRANSCRIBED, SUMMARIZED, run("summarize", "failed", error="boom")],
            action("Not published", "Publish…"),
        ),
        (
            [
                TRANSCRIBED,
                SUMMARIZED,
                run("publish_gitlab", "succeeded", output=f"{ISSUE}#note_302", link=ISSUE),
            ],
            action("Succeeded", "Publish again…", output=f"{ISSUE}#note_302", link=ISSUE),
        ),
        # Retry asks for the link again, starting from the failed run's.
        (
            [
                TRANSCRIBED,
                SUMMARIZED,
                run(
                    "publish_gitlab",
                    "failed",
                    error="Could not upload the audio: it is over gitlab.example.com's limit",
                    details="run-2.log",
                    link=ISSUE,
                ),
            ],
            action(
                "Failed: Could not upload the audio: it is over gitlab.example.com's limit",
                "Retry…",
                failed=True,
                details="run-2.log",
                link=ISSUE,
            ),
        ),
        ([TRANSCRIBED], action("Not published", "Publish…", disabled="Summarize first")),
    ],
)
def test_publish_to_gitlab_waits_for_a_summary_and_asks_for_a_link(
    runs: list[store.Run], expected: ActionView
) -> None:
    assert shown(runs).publish_gitlab == expected


def test_without_glab_publish_to_gitlab_says_how_to_install_it() -> None:
    view = shown([TRANSCRIBED, SUMMARIZED], missing_tools={"publish_gitlab": GLAB_MISSING})

    assert view.publish_gitlab == action(
        f"Not published · {GLAB_MISSING}", "Publish…", disabled=GLAB_MISSING
    )
    # Still recording, or without a summary, it says how to install glab all the same.
    assert shown(
        [], {"stopped_at": None}, missing_tools={"publish_gitlab": GLAB_MISSING}
    ).publish_gitlab == action(
        f"Not published · {GLAB_MISSING}", "Publish…", disabled="Still recording"
    )
    assert (
        shown([], missing_tools={"publish_gitlab": GLAB_MISSING}).publish_gitlab.disabled
        == GLAB_MISSING
    )


def test_while_the_window_publishes_to_gitlab_nothing_else_can_be_pressed() -> None:
    published = run("publish_gitlab", "succeeded", output=f"{ISSUE}#note_1", link=ISSUE)

    assert shown(
        [TRANSCRIBED, SUMMARIZED, published], running=("publish_gitlab",)
    ).publish_gitlab == action(
        "Running", "Publish again…", disabled="Publishing", output=f"{ISSUE}#note_1"
    )


GITHUB_ISSUE = "https://github.com/owner/repo/issues/7"
COMMENT = f"{GITHUB_ISSUE}#issuecomment-302"
GH_MISSING = "gh not found: install gh 2.45.0 or newer"


@pytest.mark.parametrize(
    ("runs", "expected"),
    [
        ([TRANSCRIBED, SUMMARIZED], action("Not published", "Publish…")),
        (
            [
                TRANSCRIBED,
                SUMMARIZED,
                run(
                    "publish_github",
                    "succeeded",
                    output=COMMENT,
                    link=GITHUB_ISSUE,
                    note="Published without the audio: GitHub takes no audio files",
                ),
            ],
            action(
                "Succeeded · Published without the audio: GitHub takes no audio files",
                "Publish again…",
                output=COMMENT,
                link=GITHUB_ISSUE,
            ),
        ),
        # Retry asks for the link again, starting from the failed run's.
        (
            [
                TRANSCRIBED,
                SUMMARIZED,
                run(
                    "publish_github",
                    "failed",
                    error="Could not comment on issue #7: boom",
                    details="run-2.log",
                    link=GITHUB_ISSUE,
                ),
            ],
            action(
                "Failed: Could not comment on issue #7: boom",
                "Retry…",
                failed=True,
                details="run-2.log",
                link=GITHUB_ISSUE,
            ),
        ),
        # Another publisher's link is not GitHub's to start from.
        (
            [TRANSCRIBED, SUMMARIZED, run("publish_gitlab", "failed", link=ISSUE)],
            action("Not published", "Publish…"),
        ),
        ([TRANSCRIBED], action("Not published", "Publish…", disabled="Summarize first")),
    ],
)
def test_publish_to_github_waits_for_a_summary_and_asks_for_a_link(
    runs: list[store.Run], expected: ActionView
) -> None:
    assert shown(runs).publish_github == expected


def test_without_gh_publish_to_github_says_how_to_install_it() -> None:
    view = shown([TRANSCRIBED, SUMMARIZED], missing_tools={"publish_github": GH_MISSING})

    assert view.publish_github == action(
        f"Not published · {GH_MISSING}", "Publish…", disabled=GH_MISSING
    )
    # Glab's absence is GitLab's alone.
    assert shown(
        [TRANSCRIBED, SUMMARIZED], missing_tools={"publish_gitlab": GLAB_MISSING}
    ).publish_github == action("Not published", "Publish…")


def test_while_the_window_publishes_to_github_nothing_else_can_be_pressed() -> None:
    published = run("publish_github", "succeeded", output=COMMENT, link=GITHUB_ISSUE)

    assert shown(
        [TRANSCRIBED, SUMMARIZED, published], running=("publish_github",)
    ).publish_github == action("Running", "Publish again…", disabled="Publishing", output=COMMENT)


def test_a_publish_to_github_command_that_died_says_so() -> None:
    assert unrecorded_failure(
        [run("publish_github", "running")],
        "publish_github",
        "Traceback:\nRuntimeError: boom\n",
        exited_ok=False,
        known=0,
    ) == ("Publish to GitHub stopped: RuntimeError: boom")


@pytest.mark.parametrize(
    ("runs", "warning"),
    [
        ([], False),
        ([run("transcribe", "failed")], True),
        ([run("publish_agaric", "failed")], True),
        ([run("transcribe", "failed"), run("transcribe", "queued")], False),
        ([run("transcribe", "cancelled"), run("publish_agaric", "succeeded")], False),
        ([run("transcribe", "succeeded"), run("publish_agaric", "failed")], True),
        ([run("summarize", "failed")], True),
        ([run("summarize", "failed"), run("summarize", "succeeded")], False),
        ([run("publish_gitlab", "failed")], True),
        ([run("publish_github", "failed")], True),
    ],
)
def test_a_warning_marks_a_recording_whose_last_run_of_an_action_failed(
    runs: list[store.Run], *, warning: bool
) -> None:
    assert shown(runs).warning is warning


@pytest.mark.parametrize("action", ["publish_gitlab", "publish_github"])
def test_a_publisher_the_settings_turn_off_is_hidden_and_its_failure_marks_nothing(
    action: str,
) -> None:
    runs = [run(action, "failed")]
    on = shown(runs)
    off = row(recording(), runs, store.TRACKS, running=(), missing_tools={}, turned_off=[action])

    assert (getattr(on, action).shown, on.warning) == (True, True)
    assert (getattr(off, action).shown, off.warning) == (False, False)
    assert (off.publish.shown, off.summarize.shown) == (True, True)


@pytest.mark.parametrize(
    ("typed", "name"),
    [
        ("Weekly sync", "Weekly sync"),
        ("  Weekly sync \n", "Weekly sync"),
        ("Weekly\tsync  with\nAna", "Weekly sync with Ana"),
        ("", None),
        (" \t\n", None),
    ],
)
def test_clean_name_is_one_line_or_nothing(typed: str, name: str | None) -> None:
    assert clean_name(typed) == name


@given(st.text())
def test_a_clean_name_has_no_stray_space_and_cleans_to_itself(typed: str) -> None:
    name = clean_name(typed)

    if name is None:
        assert typed.split() == []
    else:
        assert name == " ".join(typed.split())
        assert clean_name(name) == name


@pytest.mark.parametrize(
    ("exited_ok", "runs", "stderr", "message"),
    [
        (True, [run("publish_agaric", "succeeded")], "", None),
        (False, [run("publish_agaric", "failed", error="Agaric isn't running")], "", None),
        (
            False,
            [],
            "usage: minutas [-h]\nminutas: error: invalid choice: 'publish'\n",
            "Publish to Agaric stopped: minutas: error: invalid choice: 'publish'",
        ),
        (
            False,
            [run("publish_agaric", "running")],
            "Traceback (most recent call last):\nKeyError: 'page'\n\n",
            "Publish to Agaric stopped: KeyError: 'page'",
        ),
        (
            False,
            [run("transcribe", "failed"), run("publish_agaric", "succeeded")],
            "",
            "Publish to Agaric stopped without saying why",
        ),
    ],
)
def test_a_publish_command_that_died_without_a_failed_run_is_reported(
    *, exited_ok: bool, runs: list[store.Run], stderr: str, message: str | None
) -> None:
    assert unrecorded_failure(runs, "publish_agaric", stderr, exited_ok=exited_ok, known=0) == (
        message
    )


def test_a_publish_to_gitlab_command_that_died_says_so() -> None:
    assert unrecorded_failure(
        [run("publish_gitlab", "running")],
        "publish_gitlab",
        "Traceback:\nRuntimeError: boom\n",
        exited_ok=False,
        known=0,
    ) == ("Publish to GitLab stopped: RuntimeError: boom")


def test_a_summarize_command_that_died_says_so_and_ignores_publish_runs() -> None:
    runs = [run("publish_agaric", "failed"), run("summarize", "running")]

    assert unrecorded_failure(
        runs, "summarize", "Traceback:\nRuntimeError: boom\n", exited_ok=False, known=0
    ) == ("Summarize stopped: RuntimeError: boom")
    assert (
        unrecorded_failure(
            [*runs, run("summarize", "failed")], "summarize", "", exited_ok=False, known=0
        )
        is None
    )


def test_an_earlier_failed_publish_does_not_hide_a_retry_that_died() -> None:
    # Retry on a failed publish whose command dies before it records a run: the newest publish
    # run is still the earlier failure, which says nothing about this press.
    earlier = [run("publish_agaric", "failed", error="Agaric isn't running")]

    assert unrecorded_failure(
        earlier,
        "publish_agaric",
        "ModuleNotFoundError: No module named 'keyring'\n",
        exited_ok=False,
        known=1,
    ) == ("Publish to Agaric stopped: ModuleNotFoundError: No module named 'keyring'")


def a_run() -> st.SearchStrategy[store.Run]:
    return st.builds(
        lambda action, status, error, details, output, choice, prompt, link, progress: run(
            action,
            status,
            error=error if status == "failed" else None,
            details=details,
            output=output if status == "succeeded" else None,
            choice=choice if status == "failed" else None,
            prompt=prompt,
            link=link,
            **({} if progress is None or status != "running" else {"progress": progress}),
        ),
        st.sampled_from(store.ACTIONS),
        st.sampled_from(STATUSES),
        st.text(min_size=1, max_size=20),
        st.none() | st.just("run.log"),
        st.sampled_from(
            ["transcript.md", "agaric://page/01HX", "agaric://page/01HY", f"{ISSUE}#note_1"]
        ),
        st.sampled_from(
            [
                None,
                {"kind": "name_taken", "page_id": "01HX"},
                {"kind": "name_taken", "page_id": "01HY"},
                {"kind": "rename_taken"},
            ]
        ),
        st.sampled_from(["Summarize this meeting.", "Only the blockers."]),
        st.sampled_from(
            [ISSUE, "https://gitlab.example.com/group/project", "https://github.com/owner/repo"]
        ),
        st.none()
        | st.builds(
            lambda phase, percent: store.Progress(phase=phase, percent=percent),
            st.sampled_from(["identifying speakers", "transcribing"]),
            st.integers(min_value=0, max_value=100),
        ),
    )


Row = tuple[store.Recording, list[store.Run], tuple[str, ...], tuple[str, ...], dict[str, str]]


def a_row() -> st.SearchStrategy[Row]:
    return st.tuples(
        st.builds(
            lambda stopped, incomplete: recording(
                stopped_at="2026-11-18T13:36:16+01:00" if stopped else None, incomplete=incomplete
            ),
            st.booleans(),
            st.booleans(),
        ),
        st.lists(a_run(), max_size=8),
        st.sets(st.sampled_from(store.TRACKS)).map(lambda names: tuple(sorted(names))),
        st.sets(
            st.sampled_from(["publish_agaric", "publish_gitlab", "publish_github", "summarize"])
        ).map(tuple),
        st.fixed_dictionaries(
            {
                "summarize": st.sampled_from(["", MISSING]),
                "publish_gitlab": st.sampled_from(["", GLAB_MISSING]),
                "publish_github": st.sampled_from(["", GH_MISSING]),
            }
        ),
    )


def latest(runs: list[store.Run], action: str) -> tuple[int, store.Run] | None:
    of_action = [(index, run) for index, run in enumerate(runs) if run["action"] == action]
    return of_action[-1] if of_action else None


@given(a_row())
def test_nothing_goes_to_the_trash_while_it_is_recorded_transcribed_or_worked_on(
    case: Row,
) -> None:
    a_recording, runs, tracks, running, missing_tools = case

    view = row(a_recording, runs, tracks, running=running, missing_tools=missing_tools)

    stopped = a_recording["stopped_at"] is not None
    in_progress = any(
        r["action"] == "transcribe" and r["status"] in {"queued", "running"} for r in runs
    )
    assert (view.trash_disabled == "") is (stopped and not in_progress and not running)


@given(a_row())
def test_every_row_keeps_the_rules(case: Row) -> None:
    a_recording, runs, tracks, running, missing_tools = case
    missing, no_glab = missing_tools["summarize"], missing_tools["publish_gitlab"]
    no_gh = missing_tools["publish_github"]
    publishing, summarizing = "publish_agaric" in running, "summarize" in running
    publishing_gitlab = "publish_gitlab" in running
    publishing_github = "publish_github" in running
    stopped = a_recording["stopped_at"] is not None
    transcription, publication = latest(runs, "transcribe"), latest(runs, "publish_agaric")
    summary, gitlab_publication = latest(runs, "summarize"), latest(runs, "publish_gitlab")
    github_publication = latest(runs, "publish_github")

    view = row(
        a_recording,
        runs,
        tracks,
        running=running,
        missing_tools=missing_tools,
    )

    # Cancel is for the latest Transcribe run, while it is queued or running, and only then.
    transcribing = transcription is not None and transcription[1]["status"] in {"queued", "running"}
    assert (view.transcribe.label == "Cancel") is transcribing
    assert view.transcribe.cancels == (
        transcription[0] if transcribing and transcription is not None else None
    )
    assert view.publish.cancels is None
    assert view.publish_gitlab.cancels is None
    assert view.publish_github.cancels is None
    # Nothing starts a transcription without audio, or during the recording; nothing deletes
    # audio that is missing, being recorded, or being transcribed.
    # Cancel can always be pressed.
    assert (view.transcribe.disabled == "") is (transcribing or (stopped and tracks != ()))
    assert (view.delete_disabled == "") is (stopped and tracks != () and not transcribing)
    assert [track.key for track in view.tracks if track.available] == (
        [*(name for name in store.TRACKS if name in tracks), *(["mixed"] if tracks else [])]
        if stopped
        else []
    )
    # A failure is shown, with its reason, exactly when the latest run of the action failed.
    for shown_action, last, running, missing_tool in (
        (view.transcribe, transcription, False, ""),
        (view.summarize, summary, summarizing, missing),
        (view.publish, publication, publishing, ""),
        (view.publish_gitlab, gitlab_publication, publishing_gitlab, no_glab),
        (view.publish_github, github_publication, publishing_github, no_gh),
    ):
        failed = last is not None and last[1]["status"] == "failed"
        if not running:
            assert shown_action.failed is failed
            if failed and last is not None:
                assert shown_action.result.removesuffix(f" · {missing_tool}") == (
                    f"Failed: {last[1]['error']}"
                )
                assert shown_action.details == last[1]["details"]
            else:
                assert shown_action.details is None
            # Without its tool, the row says how to install it, whatever it shows besides.
            assert shown_action.result.endswith(f" · {missing_tool}") is bool(missing_tool)
    assert view.warning is any(
        last is not None and last[1]["status"] == "failed"
        for last in (transcription, summary, publication, gitlab_publication, github_publication)
    )
    # The link is the newest output the action ever produced.
    for shown_action, name in (
        (view.transcribe, "transcribe"),
        (view.summarize, "summarize"),
        (view.publish, "publish_agaric"),
        (view.publish_gitlab, "publish_gitlab"),
        (view.publish_github, "publish_github"),
    ):
        outputs = [r["output"] for r in runs if r["action"] == name and r["status"] == "succeeded"]
        assert shown_action.output == (outputs[-1] if outputs else None)
    # Rename, and Use that page when the run names one, answer the latest publish run, and
    # never while one is running.
    choice = None if publication is None else publication[1].get("choice")
    asked = None if publishing or not stopped else choice
    assert view.publish.renames is (asked is not None)
    assert view.publish.taken_by == (None if asked is None else asked.get("page_id"))
    assert (view.publish.disabled == "") is (stopped and not publishing)
    # Summarize needs a transcript, from a transcription that succeeded, and is pressed once at
    # a time; Retry, with the same prompt, follows a run that failed or was cancelled.
    transcribed = any(r["action"] == "transcribe" and r["status"] == "succeeded" for r in runs)
    assert (view.summarize.disabled == "") is (
        stopped and transcribed and not summarizing and not missing
    )
    retries = summary is not None and summary[1]["status"] in {"failed", "cancelled"}
    assert view.summarize.label == ("Retry" if retries and not summarizing else "")
    if retries and not summarizing and summary is not None:
        assert view.summarize.prompt == summary[1].get("prompt")
    assert view.summarize.menu == (
        "Summarize again" if view.summarize.output is not None else "Summarize"
    )
    # Publish to GitLab needs a summary and glab, and is pressed once at a time; every press
    # asks for a link, starting from the latest run's.
    summarized = view.summarize.output is not None
    assert (view.publish_gitlab.disabled == "") is (
        stopped and summarized and not publishing_gitlab and not no_glab
    )
    assert view.publish_gitlab.label.endswith("…")
    if not publishing_gitlab:
        assert view.publish_gitlab.link == (
            None if gitlab_publication is None else gitlab_publication[1].get("link")
        )
    assert (
        view.transcribe.menu,
        view.publish.menu,
        view.publish_gitlab.menu,
        view.publish_github.menu,
    ) == (None,) * 4


@given(a_row())
def test_publish_to_github_keeps_gitlabs_rules_with_gh(case: Row) -> None:
    a_recording, runs, tracks, running, missing_tools = case
    publishing = "publish_github" in running
    publication = latest(runs, "publish_github")

    view = row(a_recording, runs, tracks, running=running, missing_tools=missing_tools)

    summarized = view.summarize.output is not None
    assert (view.publish_github.disabled == "") is (
        a_recording["stopped_at"] is not None
        and summarized
        and not publishing
        and not missing_tools["publish_github"]
    )
    assert view.publish_github.label.endswith("…")
    if not publishing:
        assert view.publish_github.link == (
            None if publication is None else publication[1].get("link")
        )


@given(a_row())
def test_only_a_running_transcription_shows_how_far_it_has_got(case: Row) -> None:
    a_recording, runs, tracks, running, missing_tools = case
    transcription = latest(runs, "transcribe")

    view = row(a_recording, runs, tracks, running=running, missing_tools=missing_tools)

    # Its phase and the percent of it done, from the start of the phase.
    running_now = transcription is not None and transcription[1]["status"] == "running"
    assert (view.transcribe.progress is not None) is running_now
    progress = None if transcription is None else transcription[1].get("progress")
    if running_now and progress is not None:
        assert view.transcribe.result == (
            f"{progress['phase'].capitalize()} · {progress['percent']}%"
        )
        assert view.transcribe.progress == progress["percent"] / 100
    assert (view.summarize.progress, view.publish.progress, view.publish_gitlab.progress) == (
        None,
        None,
        None,
    )


def test_the_audio_files_say_until_when_the_age_limit_keeps_them() -> None:
    view = row(
        recording(),
        [run("transcribe", "succeeded", output="transcript.md")],
        store.TRACKS,
        running=(),
        missing_tools={},
        age_limit_days=30,
    )

    # In the recording's own time zone, as its start is.
    assert view.kept_until == "Kept until 2026-12-18 13:05"


@given(
    case=a_row(),
    age_limit_days=st.none() | st.integers(min_value=1, max_value=400),
    transcribed_last=st.booleans(),
)
def test_a_row_says_when_the_age_limit_deletes_its_audio_only_when_it_may(
    case: Row, age_limit_days: int | None, *, transcribed_last: bool
) -> None:
    a_recording, runs, tracks, running, missing_tools = case
    if transcribed_last:
        runs = [*runs, run("transcribe", "succeeded", output="transcript.md")]
    transcription = latest(runs, "transcribe")

    view = row(
        a_recording,
        runs,
        tracks,
        running=running,
        missing_tools=missing_tools,
        age_limit_days=age_limit_days,
    )

    # Audio is never deleted before it has been transcribed, nor while it is being recorded.
    may_go = (
        age_limit_days is not None
        and tracks != ()
        and a_recording["stopped_at"] is not None
        and transcription is not None
        and transcription[1]["status"] == "succeeded"
    )
    assert (view.kept_until != "") is may_go


BOTH_SPACES = "01HZPERSONAL\tPersonal\n01HZWORK\tWork\n"


def test_agaric_with_one_space_says_where_it_publishes_and_shows_it_chosen() -> None:
    assert agaric(
        "01HZWORK\tWork\n", "The stored agent token publishes to Work.\n", "01HZWORK"
    ) == AgaricView(
        said="The stored agent token publishes to Work.",
        choices=(("01HZWORK", "Work"),),
        chosen=0,
    )


@pytest.mark.parametrize(
    ("space_id", "chosen"), [("01HZWORK", 1), ("01HZPERSONAL", 0), (None, None), ("01HZGONE", None)]
)
def test_agaric_offers_several_spaces_by_name_with_the_one_set_chosen(
    space_id: str | None, chosen: int | None
) -> None:
    assert agaric(BOTH_SPACES, "said\n", space_id) == AgaricView(
        said="said",
        choices=(("01HZPERSONAL", "Personal"), ("01HZWORK", "Work")),
        chosen=chosen,
    )


def test_agaric_out_of_reach_says_the_fix_it_was_given_last() -> None:
    stderr = "Traceback, or a warning first\n  Agaric isn't running: start it  \n\n"

    assert agaric("", stderr, "01HZWORK") == AgaricView(
        said="Agaric isn't running: start it", choices=(), chosen=None
    )


def test_agaric_that_said_nothing_says_so() -> None:
    assert agaric("", "", None).said == "Asking Agaric stopped without saying why"


GOES = (
    "is over the new limits and is deleted now, for good. The transcripts and everything "
    "published stay."
)


@pytest.mark.parametrize(
    ("over", "said"),
    [
        (0, "No audio is over the new limits, so nothing is deleted now."),
        (1, f"The audio of 1 recording, 1.2 GB, {GOES}"),
        (3, f"The audio of 3 recordings, 1.2 GB, {GOES}"),
    ],
)
def test_the_limits_warning_says_how_much_audio_goes_now(over: int, said: str) -> None:
    assert limits_warning(over, "1.2 GB") == said


@pytest.mark.parametrize(
    ("typed", "found"),
    [
        ("", True),
        ("  ", True),
        ("jose", True),
        ("JOSÉ", True),
        ("perez weekly", True),
        ("Pérez  José", True),
        ("sync", True),
        ("2026-11-18", True),
        ("arrancamos", True),
        ("ana", False),
        ("jose ana", False),
        ("josé-pérez", False),
    ],
)
def test_search_finds_every_word_typed_whatever_its_case_and_accents(
    typed: str, *, found: bool
) -> None:
    view = row(recording(name="Weekly sync"), [], store.TRACKS, running=(), missing_tools={})
    text = searched(view, "[00:00:04] **José Pérez:** Arrancamos.\n")

    assert matches(typed, text) is found


def test_search_looks_in_the_name_the_subtitle_and_the_transcript() -> None:
    view = row(recording(name="Weekly Sync"), [], store.TRACKS, running=(), missing_tools={})

    assert searched(view, "**Ana Díaz:** Sí.\n") == (
        "weekly sync\n2026-11-18 13:05 · 30 min\n**ana diaz:** si.\n"
    )


SPANISH = "abcdefghijklmnopqrstuvwxyzáéíóúüñ"
ACCENTLESS = str.maketrans("ÁÉÍÓÚÜÑ", "AEIOUUN")


@given(st.text(alphabet=f"{SPANISH}{SPANISH.upper()} .\n"), st.data())
def test_any_word_of_a_text_finds_it_in_capitals_and_without_accents(
    text: str, data: st.DataObject
) -> None:
    words = text.split()
    chosen = data.draw(st.lists(st.sampled_from(words)) if words else st.just([]))

    assert matches(" ".join(word.upper().translate(ACCENTLESS) for word in chosen), folded(text))


@given(st.text(), st.text(), st.text())
def test_typing_more_words_only_narrows_the_search(first: str, second: str, text: str) -> None:
    both = matches(f"{first} {second}", folded(text))

    assert both == (matches(first, folded(text)) and matches(second, folded(text)))


@given(st.text(alphabet=f"{SPANISH.replace('z', '')} \n"), st.text(alphabet=SPANISH))
def test_a_word_with_a_letter_the_text_lacks_finds_nothing(text: str, word: str) -> None:
    assert matches(f"{word}Z", folded(text)) is False


INSTALLED = "uv: ok\nApp: installed /home/ana/.local/share/minutas/app and the minutas command\n"
REOPEN = "Close this window and open it again to run the new version."
LOGGED_OUT = "\nLeft to do:\n- Log out and back in to load the top-bar extension.\n"


@pytest.mark.parametrize(
    ("said", "shown"),
    [
        (
            f"Updating to v0.4.0.\n{INSTALLED}",
            UpdateView("Updated", f"Updated to v0.4.0. {REOPEN}"),
        ),
        (
            f"Updating to v0.4.0.\n{INSTALLED}{LOGGED_OUT}",
            UpdateView(
                "Updated",
                f"Updated to v0.4.0. {REOPEN} Log out and back in to load the top-bar extension.",
            ),
        ),
        (
            "Already on the latest release, v0.4.0.\nuv: ok\nApp: ok\n",
            UpdateView("Up to date", "Already on the latest release, v0.4.0."),
        ),
    ],
)
def test_an_update_that_worked_says_what_to_do_next(said: str, shown: UpdateView) -> None:
    assert update(said, exited_ok=True) == shown


def test_a_failed_update_says_the_fix_it_was_given_last() -> None:
    said = (
        "Updating to v0.4.0.\nSystem packages: ok\n"
        "Hugging Face token: failed: none in the GNOME keyring  \n\n"
    )

    assert update(said, exited_ok=False) == UpdateView(
        "Update failed", "Hugging Face token: failed: none in the GNOME keyring"
    )


def test_a_failed_update_that_said_nothing_says_so() -> None:
    assert update("", exited_ok=False).body == "minutas update stopped without saying why"


@pytest.mark.parametrize(
    ("written", "shown"),
    [
        # Before install.sh's first step.
        ("", UpdatingView("Updating Minutas…", None)),
        (
            '{"phase": "Speech environment"}\n',
            UpdatingView("Updating Minutas: Speech environment", None),
        ),
        (
            '{"phase": "Models", "percent": 42}\n',
            UpdatingView("Updating Minutas: Models · 42%", 0.42),
        ),
        # From a newer install.sh that says more: what this window knows of it is shown.
        (
            '{"phase": "Models", "percent": 7, "remaining": "2 min"}',
            UpdatingView("Updating Minutas: Models · 7%", 0.07),
        ),
        # Another shape altogether: only that it is updating.
        ('{"step": 3}', UpdatingView("Updating Minutas…", None)),
        ('{"phase": "Models", "percent": "42"}', UpdatingView("Updating Minutas…", None)),
    ],
)
def test_while_an_update_runs_it_says_the_step_and_how_far_it_has_got(
    written: str, shown: UpdatingView
) -> None:
    assert updating(written) == shown
