"""Import aus anderen Notiz-Tools: je Quelle ein Leser, ein gemeinsamer Schreiber."""
from __future__ import annotations

from typing import Any

from .model import ImportReader, ProgressCallback
from .onenote import OneNoteReader
from ..vault import VaultManager

READERS = {OneNoteReader.kind: OneNoteReader}


def create_reader(
    kind: str, source_paths: list[str], options: Any, vault: VaultManager, progress_callback: ProgressCallback | None = None
) -> ImportReader:
    return READERS[kind](source_paths, options, vault, progress_callback)
