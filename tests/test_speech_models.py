"""speech_models, with a stand-in huggingface_hub: no network and no Hugging Face account."""

import json
import os
import subprocess
import sys
import threading
import types
from collections.abc import Callable
from pathlib import Path
from typing import override

import pytest

from minutas import speech_models
from minutas.speech_models import PROGRESS, Model

COHERE = Model("CohereLabs/cohere-transcribe-2.0", "48365bd7", ("*.json", "model.safetensors"))
PYANNOTE = Model("pyannote/speaker-diarization-community-1", "3533c8cf", ("*",))
SPECS = [
    " ".join((model.repository, model.revision, *model.patterns)) for model in (COHERE, PYANNOTE)
]
FILES = {
    COHERE.repository: {
        "config.json": 1,
        "alignment_tokenizer/tokenizer.json": 2,
        "model.safetensors": 1000,
        "fp8_scales.safetensors": 3,
        "README.md": 5,
    },
    PYANNOTE.repository: {"config.yaml": 10, "embedding/pytorch_model.bin": 200},
}
# What an earlier Minutas pinned.
PARAKEET = "nvidia/parakeet-tdt-0.6b-v3"


def left_behind(cache: Path) -> Path:
    """An earlier Minutas's model in the cache, its weights and the folder unpacked beside them."""
    folder = speech_models.cached(cache, PARAKEET)
    (folder / "blobs").mkdir(parents=True)
    (folder / "blobs" / "0123abcd").write_text("weights")
    (folder / "snapshots" / "541d1f99" / "parakeet").mkdir(parents=True)
    return folder


class GatedRepoError(Exception):
    """As huggingface_hub raises it for a repository whose conditions the account hasn't
    accepted."""


class FakeHub:
    """Stands in for huggingface_hub: lists FILES and records what it is asked to download."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, str]] = []
        self.downloaded: list[tuple[str, str, Path, list[str]]] = []
        self.gated: set[str] = set()
        # Sized up, then refused when downloaded: a download that fails midway.
        self.downloads_fail = False

    def model_info(
        self, repository: str, *, revision: str, files_metadata: bool
    ) -> types.SimpleNamespace:
        assert files_metadata is True
        self.asked.append((repository, revision))
        if repository in self.gated:
            raise GatedRepoError
        siblings = [
            types.SimpleNamespace(rfilename=name, size=size)
            for name, size in FILES[repository].items()
        ]
        return types.SimpleNamespace(siblings=siblings)

    def snapshot_download(
        self, *, repo_id: str, revision: str, cache_dir: Path, allow_patterns: list[str]
    ) -> None:
        self.downloaded.append((repo_id, revision, cache_dir, allow_patterns))
        if repo_id in self.gated or self.downloads_fail:
            raise GatedRepoError


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> FakeHub:
    fake = FakeHub()
    modules = {
        "huggingface_hub": {"HfApi": lambda: fake, "snapshot_download": fake.snapshot_download},
        "huggingface_hub.errors": {"GatedRepoError": GatedRepoError},
    }
    for name, attributes in modules.items():
        module = types.ModuleType(name)
        vars(module).update(attributes)
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.delenv(PROGRESS, raising=False)
    return fake


class Reported:
    """Stands in for report, in its thread: keeps what it was given until main stops it."""

    def __init__(self) -> None:
        self.given: list[tuple[Path, Path, list[Model], int]] = []
        self.stopped = 0

    def __call__(
        self,
        progress: Path,
        cache: Path,
        models: list[Model],
        total: int,
        stop: threading.Event,
    ) -> None:
        self.given.append((progress, cache, models, total))
        stop.wait()
        self.stopped += 1


@pytest.fixture
def reported(monkeypatch: pytest.MonkeyPatch) -> Reported:
    fake = Reported()
    monkeypatch.setattr(speech_models, "report", fake)
    return fake


def test_each_model_is_fetched_at_its_revision_with_its_files_and_nothing_is_reported(
    hub: FakeHub, reported: Reported, tmp_path: Path
) -> None:
    speech_models.main([str(tmp_path), *SPECS])

    assert hub.downloaded == [
        (COHERE.repository, COHERE.revision, tmp_path, ["*.json", "model.safetensors"]),
        (PYANNOTE.repository, PYANNOTE.revision, tmp_path, ["*"]),
    ]
    assert (hub.asked, reported.given) == ([], [])


def test_once_every_model_is_there_the_cache_s_other_models_are_deleted(
    hub: FakeHub, tmp_path: Path
) -> None:
    old = left_behind(tmp_path)
    pinned = speech_models.cached(tmp_path, COHERE.repository) / "blobs"
    pinned.mkdir(parents=True)
    (tmp_path / ".locks").mkdir()

    speech_models.main([str(tmp_path), *SPECS])

    assert len(hub.downloaded) == 2
    assert not old.exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        ".locks",
        "models--CohereLabs--cohere-transcribe-2.0",
    ]


def test_under_update_minutas_it_reports_against_the_files_the_snapshots_lack(
    hub: FakeHub, reported: Reported, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    progress = tmp_path / "update.progress"
    monkeypatch.setenv(PROGRESS, str(progress))
    snapshot = speech_models.cached(tmp_path, PYANNOTE.repository) / "snapshots" / PYANNOTE.revision
    snapshot.mkdir(parents=True)
    (snapshot / "config.yaml").write_text("fetched before")

    speech_models.main([str(tmp_path), *SPECS])

    assert reported.stopped == 1
    assert hub.asked == [
        (COHERE.repository, COHERE.revision),
        (PYANNOTE.repository, PYANNOTE.revision),
    ]
    # Cohere's JSON, nested ones included, and weights, and pyannote's embedding: the README and
    # the FP8 scales match no pattern, and pyannote's config is there.
    assert reported.given == [(progress, tmp_path, [COHERE, PYANNOTE], 1203)]
    assert len(hub.downloaded) == 2


def test_with_every_file_already_there_nothing_is_reported(
    hub: FakeHub, reported: Reported, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(PROGRESS, str(tmp_path / "update.progress"))
    snapshot = speech_models.cached(tmp_path, COHERE.repository) / "snapshots" / COHERE.revision
    (snapshot / "alignment_tokenizer").mkdir(parents=True)
    for name in ("config.json", "alignment_tokenizer/tokenizer.json", "model.safetensors"):
        (snapshot / name).write_text("fetched before")

    speech_models.main([str(tmp_path), SPECS[0]])

    assert reported.given == []
    assert len(hub.downloaded) == 1


@pytest.mark.parametrize("under_update", [False, True])
def test_a_gated_model_stops_saying_how_to_get_access(
    hub: FakeHub,
    reported: Reported,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    under_update: bool,
) -> None:
    if under_update:
        monkeypatch.setenv(PROGRESS, str(tmp_path / "update.progress"))
    hub.gated.add(PYANNOTE.repository)

    with pytest.raises(SystemExit) as stopped:
        speech_models.main([str(tmp_path), *SPECS])

    assert str(stopped.value.code) == (
        "Hugging Face refused pyannote/speaker-diarization-community-1. Accept its conditions at "
        "https://huggingface.co/pyannote/speaker-diarization-community-1 with the account the "
        "token belongs to. To replace the token: secret-tool clear service minutas username "
        "huggingface"
    )
    # Under Update Minutas, refused while sizing up the download: nothing was fetched.
    assert len(hub.downloaded) == (0 if under_update else 2)
    assert reported.given == []


def test_a_download_that_fails_midway_stops_the_report(
    hub: FakeHub, reported: Reported, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(PROGRESS, str(tmp_path / "update.progress"))
    hub.downloads_fail = True

    with pytest.raises(SystemExit):
        speech_models.main([str(tmp_path), *SPECS])

    # Started, then stopped and waited for before main gave up.
    assert (len(reported.given), reported.stopped) == (1, 1)


class Ticks(threading.Event):
    """A stop whose every wait first lets the download write one more chunk, and that is set
    once there are no more."""

    def __init__(self, chunks: list[Callable[[], object]]) -> None:
        super().__init__()
        self.chunks = chunks

    @override
    def wait(self, timeout: float | None = None) -> bool:
        assert timeout == speech_models.EVERY_SECONDS
        if not self.chunks:
            return True
        self.chunks.pop(0)()
        return False


def test_the_report_writes_the_whole_percent_fetched_each_time_it_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    written: list[int] = []
    monkeypatch.setattr(speech_models, "write_progress", lambda _, percent: written.append(percent))
    blobs = speech_models.cached(tmp_path, COHERE.repository) / "blobs"
    blobs.mkdir(parents=True)
    # Fetched before: not part of this download.
    (blobs / "earlier").write_bytes(b"x" * 50)
    unfinished = blobs / "abc.incomplete"

    def grow(size: int) -> Callable[[], object]:
        return lambda: unfinished.write_bytes(b"x" * size)

    progress = tmp_path / "update.progress"
    # 100 of 800 bytes, then no more, then 400, then more than was announced.
    speech_models.report(
        progress, tmp_path, [COHERE], 800, Ticks([grow(100), grow(100), grow(400), grow(1000)])
    )

    assert written == [12, 50, 100]


def test_what_is_fetched_counts_unfinished_files_and_skips_one_renamed_away(tmp_path: Path) -> None:
    for model, files in ((COHERE, {"a": 30, "b.incomplete": 7}), (PYANNOTE, {"c": 5})):
        blobs = speech_models.cached(tmp_path, model.repository) / "blobs"
        blobs.mkdir(parents=True)
        for name, size in files.items():
            (blobs / name).write_bytes(b"x" * size)
    # Listed, then gone before it is measured, as a finished download's unfinished file is.
    gone = speech_models.cached(tmp_path, PYANNOTE.repository) / "blobs" / "d.incomplete"
    gone.symlink_to(tmp_path / "renamed")

    assert speech_models.fetched(tmp_path, [COHERE, PYANNOTE]) == 42
    assert speech_models.fetched(tmp_path, [Model("not/fetched", "1", ("*",))]) == 0


def test_the_progress_is_written_whole_as_the_window_reads_it(tmp_path: Path) -> None:
    progress = tmp_path / "update.progress"

    speech_models.write_progress(progress, 42)

    assert json.loads(progress.read_text()) == {"phase": "Models", "percent": 42}
    assert sorted(path.name for path in tmp_path.iterdir()) == ["update.progress"]


FAKE_HUB = """
import json, os
from pathlib import Path

def snapshot_download(*, repo_id, revision, cache_dir, allow_patterns):
    with open(os.environ["FAKE_HUB_LOG"], "a") as log:
        log.write(json.dumps([repo_id, revision, str(cache_dir), allow_patterns]) + "\\n")

class HfApi:
    pass
"""


def test_it_runs_as_a_command_with_the_models_on_its_command_line(tmp_path: Path) -> None:
    hub = tmp_path / "site" / "huggingface_hub"
    hub.mkdir(parents=True)
    (hub / "__init__.py").write_text(FAKE_HUB)
    (hub / "errors.py").write_text("class GatedRepoError(Exception):\n    pass\n")
    log = tmp_path / "hub.log"
    cache = tmp_path / "models"
    env = {**os.environ, "PYTHONPATH": str(tmp_path / "site"), "FAKE_HUB_LOG": str(log)}
    env.pop(PROGRESS, None)

    ran = subprocess.run(  # noqa: S603 - the test's own command
        [sys.executable, "-P", "-m", "minutas.speech_models", str(cache), *SPECS],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert (ran.returncode, ran.stderr) == (0, "")
    assert [json.loads(line) for line in log.read_text().splitlines()] == [
        [COHERE.repository, COHERE.revision, str(cache), list(COHERE.patterns)],
        [PYANNOTE.repository, PYANNOTE.revision, str(cache), list(PYANNOTE.patterns)],
    ]
