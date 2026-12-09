"""Fetches the speech models install.sh pins into its model cache; runs in the speech environment.

    <speech-python> -P speech_models.py <cache> "<repository> <revision> <pattern>..."...

Each model is the files of its Hugging Face repository at that revision that match one of its
patterns. Once they are all there, it deletes the cache's other repositories: models Minutas no
longer pins.
Under Update Minutas, which names a file in MINUTAS_UPDATE_PROGRESS, it writes there how much of
the download is done each time the whole percent changes, as the window reads it:

    {"phase": "Models", "percent": 42}

On failure the last line of stderr is the reason.

huggingface_hub is imported inside main: the app's Python and the tests import this module
without it.
"""

import contextlib
import fnmatch
import json
import os
import shutil
import sys
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

PROGRESS = "MINUTAS_UPDATE_PROGRESS"
PHASE = "Models"
# How often the download is measured.
EVERY_SECONDS = 1.0


@dataclass(frozen=True)
class Model:
    repository: str
    revision: str
    patterns: tuple[str, ...]


def cached(cache: Path, repository: str) -> Path:
    """The repository's folder in a Hugging Face cache."""
    return cache / f"models--{repository.replace('/', '--')}"


def unpinned(cache: Path, models: Iterable[Model]) -> list[Path]:
    """The cache's repository folders that hold none of the models."""
    pinned = {cached(cache, model.repository) for model in models}
    return sorted(folder for folder in cache.glob("models--*") if folder not in pinned)


def to_fetch(cache: Path, model: Model, sizes: Mapping[str, int]) -> int:
    """The size of the model's files that its snapshot lacks: what its download fetches."""
    snapshot = cached(cache, model.repository) / "snapshots" / model.revision
    return sum(
        size
        for name, size in sizes.items()
        if any(fnmatch.fnmatch(name, pattern) for pattern in model.patterns)
        and not (snapshot / name).exists()
    )


def fetched(cache: Path, models: Iterable[Model]) -> int:
    """Every byte in the models' blobs, a download's unfinished file included."""
    total = 0
    for model in models:
        for blob in (cached(cache, model.repository) / "blobs").glob("*"):
            # A download ends by renaming its unfinished file: one listed may be gone.
            with contextlib.suppress(FileNotFoundError):
                total += blob.stat().st_size
    return total


def write_progress(progress: Path, percent: int) -> None:
    # Whole, by a rename: the window never reads half of it.
    partial = progress.with_name(f"{progress.name}.tmp")
    partial.write_text(json.dumps({"phase": PHASE, "percent": percent}) + "\n", encoding="utf-8")
    partial.replace(progress)


def report(
    progress: Path, cache: Path, models: Sequence[Model], total: int, stop: threading.Event
) -> None:
    """Writes the whole percent of total fetched since it started, each time it changes, until
    stop is set."""
    before = fetched(cache, models)
    shown = None
    while not stop.wait(EVERY_SECONDS):
        percent = min(100, (fetched(cache, models) - before) * 100 // total)
        if percent != shown:
            write_progress(progress, percent)
            shown = percent


def refused(repository: str) -> str:
    return (
        f"Hugging Face refused {repository}. Accept its conditions at "
        f"https://huggingface.co/{repository} with the account the token belongs to. To replace "
        "the token: secret-tool clear service minutas username huggingface"
    )


def main(argv: Sequence[str]) -> None:
    from huggingface_hub import HfApi, snapshot_download
    from huggingface_hub.errors import GatedRepoError

    cache = Path(argv[0])
    models = []
    for spec in argv[1:]:
        repository, revision, *patterns = spec.split()
        models.append(Model(repository, revision, tuple(patterns)))
    progress = os.environ.get(PROGRESS)
    total = 0
    if progress is not None:
        for model in models:
            try:
                info = HfApi().model_info(
                    model.repository, revision=model.revision, files_metadata=True
                )
            except GatedRepoError:
                sys.exit(refused(model.repository))
            sizes = {sibling.rfilename: sibling.size or 0 for sibling in info.siblings or ()}
            total += to_fetch(cache, model, sizes)
    stop = threading.Event()
    watcher = None
    if progress is not None and total:
        watcher = threading.Thread(target=report, args=(Path(progress), cache, models, total, stop))
        watcher.start()
    try:
        for model in models:
            try:
                snapshot_download(
                    repo_id=model.repository,
                    revision=model.revision,
                    cache_dir=cache,
                    allow_patterns=list(model.patterns),
                )
            except GatedRepoError:
                sys.exit(refused(model.repository))
    finally:
        stop.set()
        if watcher is not None:
            watcher.join()
    # A model left behind keeps its gigabytes on the disk for good.
    for folder in unpinned(cache, models):
        shutil.rmtree(folder)


if __name__ == "__main__":
    main(sys.argv[1:])
