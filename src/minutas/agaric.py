"""Publishes a recording to Agaric with its agaric-mcp bridge: `agaric-mcp call <tool> <json>`.

The first publish makes the meeting page with add_meeting, with the summary if there is one.
The summary is attached to the recording's block, the one that holds its files, and Agaric shows it
in the recording card under the player. Once one has succeeded, publishing again never makes a
second page: it renames that page when the recording's name changed, and attaches a summary newer
than the one it holds to the same block; the older one stays until it is removed in Agaric.
"""

import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
from collections.abc import Generator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from datetime import date, datetime
from pathlib import Path
from types import FrameType
from typing import Annotated, NamedTuple, NotRequired, TypedDict, cast

from keyring.errors import KeyringError
from pydantic import ConfigDict, Field, TypeAdapter, with_config

from minutas import settings, store

ACTION = "publish_agaric"
SUMMARIZE = "summarize"
BRIDGE = "agaric-mcp"
GST_LAUNCH = "gst-launch-1.0"
TRANSCRIPT = "transcript.md"
DEFAULT_NAME = "Meeting"
PAGE_LINK = "agaric://page/"
# The tracks' own format; Opus at 32 kbps keeps about three hours under Agaric's 50 MB cap.
ENCODED = [
    *("audioconvert", "!", "audioresample", "!", "audio/x-raw,rate=16000,channels=1"),
    *("!", "opusenc", "bitrate=32000", "!", "oggmux"),
]

# How Agaric's Settings → Agent access makes an agent's token.
TOKEN = re.compile(r"\bagt_[0-9a-f]{32}\b")

KEEP_IT = "paste the config it shows under Agaric in Minutas' Settings"
NO_TOKEN = (
    "No Agaric agent token: add an agent with read-write access to the Work space in Agaric's "
    f"Settings → Agent access, then {KEEP_IT}"
)
NO_SPACE = "No Agaric space chosen: choose one under Agaric in Minutas' Settings"
BRIDGE_MISSING = "agaric-mcp not found: install Agaric 1.0 or newer and start it once"
UPDATE_AGARIC = (
    "Update Agaric to 1.0 or newer and start it once: the agaric-mcp Minutas found has no "
    "`call` command"
)
NOT_RUNNING = "Agaric isn't running: start it and turn on Settings → Agent access"
TOKEN_REFUSED = (
    f"The agent token was revoked: add an agent in Agaric's Settings → Agent access, then {KEEP_IT}"
)
TOO_BIG = "The meeting's audio is over Agaric's 50 MB attachment cap"
UNEXPECTED = "Agaric answered without a page: see Details"
GSTREAMER_MISSING = "gst-launch-1.0 not found: run install.sh"
AUDIO_LEFT_OUT = "Published without the audio: its tracks were deleted"

# Agaric's messages, on the bridge's stderr, for the failures that have a fix of their own.
KNOWN_FAILURES = (
    # A copy from before `call` refuses it; one from before agents refuses --token first.
    ("agaric-mcp: unknown argument: ", UPDATE_AGARIC),
    ("Agaric MCP not running", NOT_RUNNING),
    ("no agent has this token", TOKEN_REFUSED),
    ("was revoked; add an agent", TOKEN_REFUSED),
    ("attachment cap", TOO_BIG),
)
# add_meeting's refusal of a new page's name, then update_block_content's, by title or alias.
NAME_TAKEN = re.compile(
    r"a page (named|titled) '.*' already exists in (the|this) space"
    r"|a page in this space has the alias '"
)


class PublishRun(store.Run):
    # The page's title as the run left it, so publishing again knows when the name changed.
    title: NotRequired[str]
    # The Summarize run whose summary the page holds, so publishing again adds only a newer one.
    summary_run: NotRequired[int]
    # The block holding the recording's files, which a later summary is attached to: on a page
    # that holds other recordings too, the page's first block holding a file may be another's.
    recording_block: NotRequired[str]


class Published(NamedTuple):
    """What a publish left in Agaric."""

    page_id: str
    title: str
    recording_block: str | None
    summary_run: int | None
    note: str | None = None


class AgaricError(Exception):
    def __init__(self, error: str, choice: store.Choice | None = None) -> None:
        super().__init__(error)
        self.choice = choice


class NameTakenError(AgaricError):
    pass


def page_title(name: str, day: date) -> str:
    """The title Agaric gives a meeting page: it trims the name, and an empty one is Meeting."""
    return f"{name.strip() or DEFAULT_NAME} {day.isoformat()}"


def first_line(output: str) -> str | None:
    return next((line.strip() for line in output.splitlines() if line.strip()), None)


def failure(stderr: str, returncode: int) -> AgaricError:
    if NAME_TAKEN.search(stderr):
        return NameTakenError(stderr)
    for marker, error in KNOWN_FAILURES:
        if marker in stderr:
            return AgaricError(error)
    reason = first_line(stderr)
    if reason is None:
        return AgaricError(f"{BRIDGE} exited with status {returncode}")
    return AgaricError(reason.removeprefix(f"{BRIDGE}: "))


def bridge() -> str:
    """Agaric's own bridge, which an AppImage of Agaric keeps current in Agaric's data folder;
    else the one on the PATH, where a .deb puts it and where a stale copy may linger."""
    # Agaric's data folder sits beside Minutas' own, in XDG_DATA_HOME.
    own = store.data_dir().parent / "com.agaric.app" / "bin" / BRIDGE
    return str(own) if own.is_file() else BRIDGE


def token_in(pasted: str) -> str | None:
    """The agent token in what Agaric gives to paste: the token alone, or the config or command
    that holds it. None when there is none."""
    found = TOKEN.search(pasted)
    return None if found is None else found.group()


@with_config(ConfigDict(strict=True))
class Space(TypedDict):
    id: str
    name: str


@with_config(ConfigDict(strict=True))
class Meeting(TypedDict):
    page_id: str
    recording_block_id: str


@with_config(ConfigDict(strict=True))
class Resolved(TypedDict):
    page_id: str


# What the calls whose answer is used answer with.
SPACES = TypeAdapter(list[Space])
MEETING = TypeAdapter(Meeting)
RESOLVED = TypeAdapter(Annotated[list[Resolved], Field(min_length=1)])


@contextmanager
def unexpected() -> Generator[None]:
    """An answer in a form its call doesn't answer with fails the run, saying so."""
    try:
        yield
    except ValueError:
        raise AgaricError(UNEXPECTED) from None


def call(token: str, tool: str, arguments: Mapping[str, object], log: Path) -> object:
    """Runs one tool and returns its result; the log gets the call, never the token."""
    request = json.dumps(arguments)
    with log.open("a") as out:
        out.write(f"$ {BRIDGE} call {tool} {request}\n")
        try:
            # No shell is involved. The bridge takes the token only as an argument, and only this
            # user can reach Agaric's socket.
            result = subprocess.run(  # noqa: S603
                [bridge(), "--token", token, "call", tool, request],
                capture_output=True,
                text=True,
                check=False,
            )
        except FileNotFoundError:
            raise AgaricError(BRIDGE_MISSING) from None
        out.write(f"{result.stdout}{result.stderr}exit status {result.returncode}\n")
    if result.returncode != 0:
        raise failure(result.stderr, result.returncode)
    with unexpected():
        return json.loads(result.stdout)


def mixed(tracks: Sequence[str], into: Sequence[str]) -> list[str]:
    """GStreamer's words for the tracks mixed into what follows: the published mix, a saved copy
    of it, or the Recordings window's player."""
    description: list[str] = ["audiomixer", "name=mix", "!", *into]
    for track in tracks:
        description += ["filesrc", f"location={track}", "!", "decodebin"]
        description += ["!", "audioconvert", "!", "audioresample", "!", "mix."]
    return description


def mix(folder: Path, work: Path, log: Path) -> Path:
    """Mixes the tracks that hold audio into one Ogg Opus file in work, a folder in folder."""
    mixed_file = work / f"{folder.name}.opus"
    # Relative locations: gst-launch re-splits its arguments on spaces.
    tracks = [f"../{name}" for name in store.TRACKS if store.has_audio(folder / name)]
    into = [*ENCODED, "!", "filesink", f"location={mixed_file.name}"]
    command = [GST_LAUNCH, "-q", *mixed(tracks, into)]
    with log.open("a") as out:
        out.write(f"$ {shlex.join(command)}\n")
        try:
            # This module's own argument list, never a shell string.
            result = subprocess.run(  # noqa: S603
                command, cwd=work, capture_output=True, text=True, check=False
            )
        except FileNotFoundError:
            raise AgaricError(GSTREAMER_MISSING) from None
        out.write(f"{result.stdout}{result.stderr}exit status {result.returncode}\n")
    if result.returncode != 0:
        reason = first_line(result.stderr) or f"{GST_LAUNCH} exited with status {result.returncode}"
        error = f"Could not mix the tracks: {reason}"
        raise AgaricError(error)
    return mixed_file


@contextmanager
def meeting_files(folder: Path, log: Path) -> Generator[dict[str, str]]:
    """The mixed tracks and a copy of the transcript, those the Settings send, removed
    afterwards.

    Both are named after the recording, so Agaric pairs them even on a page that already holds
    another recording.
    """
    with tempfile.TemporaryDirectory(dir=folder, prefix=".publish-") as work:
        files: dict[str, str] = {}
        if settings.sends(ACTION, settings.AUDIO) and store.holds_audio(folder.name):
            files["audio_path"] = str(mix(folder, Path(work), log))
        if settings.sends(ACTION, settings.TRANSCRIPT) and (folder / TRANSCRIPT).is_file():
            copy = Path(work) / f"{folder.name}.md"
            shutil.copyfile(folder / TRANSCRIPT, copy)
            files["transcript_path"] = str(copy)
        yield files


@contextmanager
def summary_file(folder: Path) -> Generator[str]:
    """A copy of the summary named after the recording, removed afterwards.

    Agaric attaches it as `<name>.summary.md`, paired with the audio of the same name. It has a
    folder of its own, as the transcript's copy has the same name.
    """
    with tempfile.TemporaryDirectory(dir=folder, prefix=".publish-") as work:
        copy = Path(work) / f"{folder.name}.md"
        shutil.copyfile(folder / store.SUMMARY, copy)
        yield str(copy)


def agent_token() -> str:
    try:
        token = settings.agaric_token()
    except KeyringError as error:
        # Raised when the person dismisses the keyring's unlock prompt, for one.
        reason = f"Could not read the Agaric agent token from the keyring: {error}"
        raise AgaricError(reason) from None
    if token is None:
        raise AgaricError(NO_TOKEN)
    return token


def latest_success(runs: list[store.Run], action: str) -> int | None:
    return next(
        (
            index
            for index, run in reversed(list(enumerate(runs)))
            if run["action"] == action and run["status"] == "succeeded"
        ),
        None,
    )


def send(recording_id: str, runs: list[store.Run], page: str | None, log: Path) -> Published:
    """Makes the page, adds the files to page, or brings the page made before up to date.

    runs is the log before this run.
    """
    token = agent_token()
    space_id = settings.agaric_space_id()
    if space_id is None:
        raise AgaricError(NO_SPACE)
    folder = store.recording_dir(recording_id)
    recording = store.load_recording(recording_id)
    day = datetime.fromisoformat(recording["started_at"]).date()
    title = page_title(recording["name"], day)
    taken = f"Agaric already has a page named {title}"
    summary_run = latest_success(runs, SUMMARIZE)
    published = latest_success(runs, ACTION)
    if page is None and published is not None:
        previous = cast("PublishRun", runs[published])
        page_id = cast("str", previous["output"]).removeprefix(PAGE_LINK)
        if previous.get("title") != title:
            rename = {"space_id": space_id, "block_id": page_id, "content": title}
            try:
                call(token, "update_block_content", rename, log)
            except NameTakenError:
                raise AgaricError(taken, store.Choice(kind="rename_taken")) from None
        block = previous.get("recording_block")
        if summary_run is not None and summary_run != previous.get("summary_run"):
            # A run from before blocks were kept knows only the page.
            target = {"page": page_id} if block is None else {"block_id": block}
            with summary_file(folder) as summary:
                meeting = {"space_id": space_id, **target, "summary_path": summary}
                call(token, "add_meeting", meeting, log)
        return Published(page_id, title, block, summary_run)
    target = (
        {"title": recording["name"], "date": day.isoformat()} if page is None else {"page": page}
    )
    # The cheapest call that proves the bridge, Agaric and the token, so their failures come
    # back at once rather than after mixing a long meeting.
    call(token, "list_spaces", {}, log)
    try:
        with meeting_files(folder, log) as files, ExitStack() as stack:
            if summary_run is not None:
                files["summary_path"] = stack.enter_context(summary_file(folder))
            answer = call(token, "add_meeting", {"space_id": space_id, **target, **files}, log)
    except NameTakenError:
        found = call(token, "resolve", {"space_id": space_id, "names": [title]}, log)
        with unexpected():
            holder = RESOLVED.validate_python(found)[0]["page_id"]
        raise AgaricError(taken, store.Choice(kind="name_taken", page_id=holder)) from None
    with unexpected():
        made = MEETING.validate_python(answer)
    # Audio the Settings leave out was left out on purpose: no note says so.
    wanted = settings.sends(ACTION, settings.AUDIO)
    note = AUDIO_LEFT_OUT if wanted and "audio_path" not in files else None
    return Published(made["page_id"], title, made["recording_block_id"], summary_run, note)


def interrupt(_signal: int, _frame: FrameType | None) -> None:
    raise AgaricError(store.INTERRUPTED)


def publish(recording_id: str, published: datetime, *, page: str | None = None) -> bool:
    """Publishes the recording, or adds its files to page, as a run in its log.

    Returns whether the run succeeded. SIGTERM, at logout or shutdown, fails the run as
    interrupted: the bridge or the mix is killed and the files made for Agaric are removed.
    """
    queued_at = published.isoformat(timespec="seconds")
    index, runs = store.start_run(
        recording_id,
        store.Run(
            action=ACTION,
            status="running",
            queued_at=queued_at,
            error=None,
            details=None,
            output=None,
        ),
    )
    run = PublishRun(
        action=ACTION,
        status="failed",
        queued_at=queued_at,
        error=None,
        details=None,
        output=None,
    )
    on_term = signal.signal(signal.SIGTERM, interrupt)
    try:
        left = send(recording_id, runs[:index], page, store.run_log(recording_id, index))
    except AgaricError as error:
        run["error"] = str(error)
        if error.choice is not None:
            run["choice"] = error.choice
    else:
        run.update(status="succeeded", output=f"{PAGE_LINK}{left.page_id}", title=left.title)
        if left.note is not None:
            run["note"] = left.note
        if left.recording_block is not None:
            run["recording_block"] = left.recording_block
        if left.summary_run is not None:
            run["summary_run"] = left.summary_run
    finally:
        signal.signal(signal.SIGTERM, on_term)
    run["details"] = store.written_log(recording_id, index)
    store.end_run(recording_id, index, run)
    return run["status"] == "succeeded"


def list_spaces() -> list[tuple[str, str]]:
    """Every space the agent token may use, as its id and name."""
    answer = call(agent_token(), "list_spaces", {}, Path(os.devnull))
    with unexpected():
        spaces = SPACES.validate_python(answer)
    return [(space["id"], space["name"]) for space in spaces]
