"""Import aus anderen Notiz-Tools: je Quelle ein Leser, ein gemeinsamer Schreiber."""
from __future__ import annotations

from typing import Any

from .evernote import EvernoteReader
from .keep import KeepReader
from .markdown import MarkdownReader
from .model import ImportReader, ProgressCallback
from .notion import NotionReader
from .onenote import OneNoteReader
from ..vault import VaultManager

READERS = {reader.kind: reader for reader in (EvernoteReader, KeepReader, MarkdownReader, NotionReader, OneNoteReader)}


def create_reader(
    kind: str, source_paths: list[str], options: Any, vault: VaultManager, progress_callback: ProgressCallback | None = None
) -> ImportReader:
    return READERS[kind](source_paths, options, vault, progress_callback)
