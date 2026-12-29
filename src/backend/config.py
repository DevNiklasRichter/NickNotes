"""Zentrale Konfigurationswerte für den NickNotes-Backendbereich."""
import os
import sys
from pathlib import Path

REVIEW_DASHBOARD_DEFAULT_DAYS = 30
REVIEW_DASHBOARD_DAYS_MIN = 1
REVIEW_DASHBOARD_DAYS_MAX = 120
REVIEW_ATTENTION_ITEMS_LIMIT = 8
REVIEW_STALE_TODO_DAYS = 30
REVIEW_COMPLETED_LIST_MAX = 200

TAG_MATCH_CONTEXT_RADIUS = 170
TAG_GROUP_DEFAULT_COLOR = "#6f4e37"

FOCUS_DASHBOARD_NOTES_SEARCH_LIMIT = 500

VAULT_MAX_MEDIA_ASSET_BYTES = 20 * 1024 * 1024
VAULT_MAX_DAILY_MIT_ITEMS = 3
VAULT_NOTE_TITLE_FALLBACK_LENGTH = 120

TASK_ESTIMATE_MINUTES_MAX = 10_000

IMPORT_MAX_SOURCE_FILES = 20
IMPORT_MAX_SOURCE_FILE_BYTES = 512 * 1024 * 1024
IMPORT_MAX_SOURCE_PATH_LENGTH = 240
# Evernote writes one file per notebook; they are streamed, so they may be large.
IMPORT_MAX_ENEX_SOURCES = 200
IMPORT_MAX_ENEX_BYTES = 8 * 1024 * 1024 * 1024
# A Google Takeout may hold other services; only notes and their attachments are read.
IMPORT_MAX_TAKEOUT_SOURCES = 200
IMPORT_MAX_TAKEOUT_BYTES = 50 * 1024 * 1024 * 1024
IMPORT_MAX_TAKEOUT_ENTRIES = 500_000
IMPORT_MAX_ARCHIVE_ENTRIES = 50_000
IMPORT_MAX_ARCHIVE_BYTES = 10 * 1024 * 1024 * 1024
IMPORT_MAX_NOTE_BYTES = 5 * 1024 * 1024
IMPORT_MAX_ATTACHMENT_BYTES = 50 * 1024 * 1024

# The reader for OneNote files is a program of its own (src/onenote-reader). The packaged service has it
# next to itself; from source it is built with "npm run build:onenote-reader".
_ONENOTE_READER_NAME = "onenote-reader.exe" if os.name == "nt" else "onenote-reader"
ONENOTE_READER = Path(
    os.environ.get("NICKNOTES_ONENOTE_READER")
    or (
        Path(sys.executable).parent / _ONENOTE_READER_NAME
        if getattr(sys, "frozen", False)
        else Path(__file__).resolve().parents[1] / "onenote-reader" / "target" / "release" / _ONENOTE_READER_NAME
    )
)
ONENOTE_IMPORT_TIMEOUT_SECONDS = 600  # per section
# The CAB library starts over for every file of a .onepkg, so large packages take disproportionately long.
ONENOTE_IMPORT_UNPACK_TIMEOUT_SECONDS = 3600
ONENOTE_IMPORT_MAX_OUTPUT_BYTES = 1024 * 1024
