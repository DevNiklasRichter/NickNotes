from __future__ import annotations

import logging
import hashlib
import sqlite3
import traceback
from contextlib import closing
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .config import FOCUS_DASHBOARD_NOTES_SEARCH_LIMIT
from .nicknotes_backend.markdown_io import parse_markdown_text, snapshot_operation, MarkdownFormatError
from .nicknotes_backend.indexer import VaultIndexer
from .nicknotes_backend.importers import create_reader
from .nicknotes_backend.importers.model import ImportSourceError
from .nicknotes_backend.importers.writer import ImportWriter
from .nicknotes_backend.projection_registry import quarantine_projection_file
from .nicknotes_backend.vault import VaultManager
from .errors import ConflictDomainError, InfrastructureDomainError, ValidationDomainError

if TYPE_CHECKING:
    from .application_services import BackendApiService

logger = logging.getLogger(__name__)


class OpenVaultUseCase:
    """Open a NoteBase and initialize runtime/session state."""

    @staticmethod
    def _is_lock_error(exc: Exception) -> bool:
        message = str(exc).lower()
        return any(token in message for token in ("database is locked", "database is busy", "locked", "busy"))

    def _open_indexer(self, vault: VaultManager) -> VaultIndexer:
        try:
            return VaultIndexer(vault.db_path)
        except sqlite3.DatabaseError as exc:
            if self._is_lock_error(exc):
                raise
            quarantine = quarantine_projection_file(vault.db_path, projection="index-db")
            if quarantine is not None:
                logger.warning("Corrupt index database recovered: %s -> %s", vault.db_path, quarantine)
                return VaultIndexer(vault.db_path)
            raise

    @snapshot_operation  # index and graph build share one parse of every source file
    def execute(self, service: "BackendApiService", req: Any, *, progress_callback: Any | None = None) -> dict[str, Any]:
        vault_path = Path(req.path).expanduser().resolve()
        if not vault_path.exists():
            raise ValidationDomainError(f"NoteBase path not found: {vault_path}", operation="open_vault", vault_id=str(vault_path))

        if service.state is service._runtime:
            service.sessions.release(vault_path)
        service.state.dispose_session()
        indexer = None
        try:
            vault = VaultManager(vault_path)
            from .nicknotes_backend.source_journal import pending_recovery
            if pending_recovery(vault):
                vault.validate_roots()
                indexer = self._open_indexer(vault)
                service.state.start_session(vault=vault, indexer=indexer)
                return {'vaultPath':str(vault_path),'noteBasePath':str(vault_path),'indexed':{},'mode':'core','tagGroups':vault.read_tag_groups(),'counts':service.counts(indexer),'graphStatus':service.graph_index_status(vault),'recoveryRequired':True}
            vault.ensure_structure()
            indexer = self._open_indexer(vault)

            if progress_callback:
                progress_callback("Index wird vorbereitet ...", 0, 0, None)
            from .nicknotes_backend.graph_watcher import graph_watcher_snapshot
            baseline = graph_watcher_snapshot(vault_path)
            indexed = indexer.reconcile_vault(vault_path, progress_callback=progress_callback)
            if progress_callback:
                progress_callback(
                    "Aufgabenstatus wird aktualisiert ...",
                    indexed.get("notes", 0) + indexed.get("tasks", 0),
                    indexed.get("notes", 0) + indexed.get("tasks", 0),
                    None,
                )
            try:
                vault.bootstrap_task_status_links(indexer)
            except OSError:
                # Task-Link bootstrap is best-effort and should not block opening the NoteBase.
                pass
            if progress_callback:
                progress_callback(
                    "Tags werden synchronisiert ...",
                    indexed.get("notes", 0) + indexed.get("tasks", 0),
                    indexed.get("notes", 0) + indexed.get("tasks", 0),
                    None,
                )
            tag_groups = vault.sync_tag_groups_with_index(indexer)
            from .nicknotes_backend.graph_index import _stable_json_hash
            from .nicknotes_backend.graph_storage import read_graph_index
            existing_graph = read_graph_index(vault.graph_index_path)
            if indexed['changed'] or indexed['deleted'] or service.graph_index_needs_rebuild(existing_graph) or existing_graph.source.get('tag_groups_hash') != _stable_json_hash(tag_groups):
                graph_status = service.rebuild_graph_projection(vault)
            else:
                graph_status = service.graph_index_status(vault, existing_graph)
            vault.projection_dirty_path.unlink(missing_ok=True)
            try:
                service.state.start_session(vault=vault, indexer=indexer)
                service.state.start_graph_watcher(baseline)
            except Exception as exc:
                service.state.graph_status.last_error = f"Graph watcher could not be started: {exc}"
                logger.exception("Graph watcher could not be started.")
        except sqlite3.DatabaseError as exc:
            if indexer:
                indexer.close()
            service.state.dispose_session()
            detail = f"Could not open NoteBase index database: {exc}"
            if self._is_lock_error(exc):
                detail = f"Could not open NoteBase because its index database is locked: {vault_path}"
                raise ConflictDomainError(
                    detail,
                    operation="open_vault",
                    vault_id=str(vault_path),
                    internal_message=str(exc),
                ) from exc
            raise InfrastructureDomainError(
                "Could not open NoteBase.",
                operation="open_vault",
                vault_id=str(vault_path),
                internal_message=str(exc),
            ) from exc
        except ValueError as exc:
            if indexer:
                indexer.close()
            service.state.dispose_session()
            raise ValidationDomainError(str(exc), operation='open_vault', vault_id=str(vault_path)) from exc
        except Exception as exc:
            if indexer:
                indexer.close()
            service.state.dispose_session()
            logger.exception("Could not open NoteBase.")
            raise InfrastructureDomainError(
                "Could not open NoteBase.",
                operation="open_vault",
                vault_id=str(vault_path),
                internal_message=str(exc),
            ) from exc

        return {
            "vaultPath": str(vault_path),
            "noteBasePath": str(vault_path),
            "indexed": indexed,
            "mode": "core",
            "tagGroups": tag_groups,
            "counts": service.counts(indexer),
            "graphStatus": graph_status,
        }


class GetFocusDashboardUseCase:
    """Tasks, to-dos, notes and today's MIT selection for the focus view; the view derives everything else."""

    def execute(self, service: "BackendApiService", date_param: str | None = None) -> dict[str, Any]:
        vault, indexer = service.require_loaded()
        day_iso = self._normalize_iso_day_param(date_param)
        payload = self._build_focus_dashboard_payload(vault=vault, indexer=indexer, day_iso=day_iso)
        payload["counts"] = service.counts(indexer)
        return payload

    @staticmethod
    def _normalize_iso_day_param(raw: str | None) -> str:
        clean = (raw or "").strip()
        if len(clean) >= 10:
            candidate = clean[:10]
            try:
                datetime.fromisoformat(candidate)
                return candidate
            except ValueError:
                pass
        return date.today().isoformat()

    @staticmethod
    def _build_focus_dashboard_payload(vault: VaultManager, indexer: VaultIndexer, day_iso: str) -> dict[str, Any]:
        tasks = indexer.list_tasks(include_done=True)
        todos = indexer.list_todos()
        notes = indexer.search_notes(query="", limit=FOCUS_DASHBOARD_NOTES_SEARCH_LIMIT)
        mit_state = vault.get_daily_mit(day_iso=day_iso)
        return {
            "date": day_iso,
            "tasks": tasks,
            "todos": todos,
            "notes": notes,
            "mitIds": mit_state.get("mit_ids", []),
            "mitNotePath": str(mit_state.get("note_path", "")),
            "focusMinutes": indexer.focus_minutes_by_day(day_iso, day_iso).get(day_iso, 0),
        }


class SaveNoteContentUseCase:
    """Save a note with consistent index and graph updates."""

    def execute(self, service: "BackendApiService", req: Any) -> dict[str, Any]:
        vault, indexer = service.require_loaded()
        normalized_path = service._resolve_note_request_path(vault=vault, raw_path=req.path, allow_missing=True)
        actual = hashlib.sha256(normalized_path.read_bytes()).hexdigest() if normalized_path.exists() else None
        if actual != req.expected_revision:
            raise ConflictDomainError('Die Notiz wurde zwischenzeitlich geändert. Bitte neu laden; dein Entwurf bleibt erhalten.')
        try:
            if len(req.content.encode('utf-8'))>5*1024*1024:
                raise MarkdownFormatError('Eine Notiz darf maximal 5 MB groß sein.')
            incoming, _ = parse_markdown_text(req.content)
            existing, _ = parse_markdown_text(normalized_path.read_text(encoding='utf-8'))
            for identity in ('id','node_id'):
                if existing.get(identity) and incoming.get(identity) != existing[identity]:
                    raise MarkdownFormatError('Die stabile Notiz-ID darf beim Speichern nicht geändert oder entfernt werden.')
            if incoming.get('due_date'):
                date.fromisoformat(str(incoming['due_date']))
            if 'status' in incoming and str(incoming['status']).lower().replace('-','_').replace(' ','_') not in {'new_topic','open','in_progress','on_hold','done'}:
                raise MarkdownFormatError('Unbekannter Task-Status.')
            if 'priority' in incoming and str(incoming['priority']).lower() not in {'l','m','h','low','medium','high'}:
                raise MarkdownFormatError('Unbekannte Priorität.')
        except (MarkdownFormatError,ValueError) as exc:
            raise ValidationDomainError(str(exc)) from exc
        # A failure below leaves through the source journal of the coordinated
        # operation, which restores the files and marks the projections for repair.
        with service.state.projection_lock:
            result = vault.save_note_document(req.path, req.content, indexer)
            tag_groups = vault.sync_tag_groups_with_index(indexer) if result.get("tag_rebuild_required") else None
            # A new title renames the file, which rewrites the links in other notes.
            link_rewrite = vault.consume_last_link_rewrite_result()
            graph_status = service.update_graph_after_note_save(
                vault=vault,
                saved_path=Path(result["path"]),
                previous_path=normalized_path,
                tag_groups=tag_groups,
                also_changed=link_rewrite["paths"],
            )
            stored = service._resolve_note_request_path(vault=vault, raw_path=result["path"]).read_bytes()
            return {
                "saved": True,
                "path": str(result["path"]),
                "revision": hashlib.sha256(stored).hexdigest(),
                "content": stored.decode('utf-8'),
                "title": str(result["title"]),
                "counts": service.counts(indexer),
                "tagGroups": tag_groups,
                "tagGroupsRebuilt": tag_groups is not None,
                "graphStatus": graph_status,
                "linkRewrite": link_rewrite,
                "repeatTask": result.get("repeat_task"),
            }


class RenameNoteUseCase:
    """Rename one note file and update derived projections."""

    def execute(self, service: "BackendApiService", req: Any) -> dict[str, Any]:
        vault, indexer = service.require_loaded()
        previous_path = service._resolve_note_request_path(vault=vault, raw_path=req.path)
        with service.state.projection_lock:
            renamed_path = vault.rename_note_file(req.path, req.new_name, indexer)
            link_rewrite = vault.consume_last_link_rewrite_result()
            return {
                "renamedPath": str(renamed_path),
                "graphStatus": service.update_graph_after_note_move(vault=vault, previous_path=previous_path, moved_path=Path(renamed_path), rewritten=link_rewrite["paths"]),
                "counts": service.counts(indexer),
                "linkRewrite": link_rewrite,
            }


class MoveNoteUseCase:
    """Move one note file and refresh graph projection."""

    def execute(self, service: "BackendApiService", req: Any) -> dict[str, Any]:
        vault, indexer = service.require_loaded()
        previous_path = service._resolve_note_request_path(vault=vault, raw_path=req.path)
        with service.state.projection_lock:
            moved_path = vault.move_note_file(req.path, req.target_group_key, indexer)
            link_rewrite = vault.consume_last_link_rewrite_result()
            return {
                "movedPath": str(moved_path),
                "graphStatus": service.update_graph_after_note_move(vault=vault, previous_path=previous_path, moved_path=Path(moved_path), rewritten=link_rewrite["paths"]),
                "counts": service.counts(indexer),
                "linkRewrite": link_rewrite,
            }


class PreviewImportUseCase:
    """Preview what an import of the selected sources would bring in."""

    def execute(self, service: "BackendApiService", req: Any) -> dict[str, Any]:
        vault, _indexer = service.require_loaded()
        try:
            with closing(create_reader(req.kind, req.source_paths, req.options, vault)) as reader:
                return reader.preview().as_dict()
        except ImportSourceError as exc:
            raise ValidationDomainError(
                exc.message,
                operation="preview_import",
                vault_id=str(vault.vault_path),
                internal_message=exc.message,
                error_code=exc.code,
                details=exc.payload(),
            ) from exc


class StartImportUseCase:
    """Run the import pipeline and refresh derived projections."""

    def execute(self, service: "BackendApiService", req: Any) -> dict[str, Any]:
        vault, indexer = service.require_loaded()
        service.state.imports.reset("Import wird vorbereitet ...")

        def update_progress(phase: str, processed: int, total: int, current_path: str | None) -> None:
            service.state.imports.update(phase=phase, processed=processed, total=total, current_path=current_path)

        try:
            logger.info("Starting %s import for %s source(s)", req.kind, len(req.source_paths))
            reader = create_reader(req.kind, req.source_paths, req.options, vault, update_progress)
            writer = ImportWriter(vault, reader, update_progress)
            result = writer.run(req.source_paths, req.target_folder)
        except ImportSourceError as exc:
            payload = exc.payload()
            service.state.imports.update(
                phase="Import fehlgeschlagen.",
                done=True,
                error=exc.message,
                error_code=exc.code,
                error_details=payload,
            )
            if exc.is_validation:
                raise ValidationDomainError(
                    exc.message,
                    operation="start_import",
                    vault_id=str(vault.vault_path),
                    internal_message=exc.message,
                    error_code=exc.code,
                    details=payload,
                ) from exc

            raise InfrastructureDomainError(
                "Unerwarteter Fehler beim Import.",
                operation="start_import",
                vault_id=str(vault.vault_path),
                internal_message=exc.message,
                error_code=exc.code,
                details=payload,
            ) from exc
        except Exception as exc:
            logger.exception("Import failed unexpectedly")
            try:
                error_log = Path.cwd() / ".tmp" / "import-error.log"
                error_log.parent.mkdir(parents=True, exist_ok=True)
                error_log.write_text(traceback.format_exc(), encoding="utf-8")
            except OSError:
                pass
            detail = f"Unerwarteter Fehler beim Import: {exc}"
            service.state.imports.update(
                phase="Import fehlgeschlagen.",
                done=True,
                error=detail,
                error_code="import.unexpected",
                error_details={"exception": str(exc)},
            )
            raise InfrastructureDomainError(
                "Unerwarteter Fehler beim Import.",
                operation="start_import",
                vault_id=str(vault.vault_path),
                internal_message=detail,
                error_code="import.unexpected",
                details={"exception": str(exc)},
            ) from exc

        service.state.imports.update(
            phase="NoteBase wird aktualisiert ...",
            processed=result.get("importedNotes", 0),
            total=max(result.get("importedNotes", 0), 1),
            current_path="",
        )
        indexed = indexer.reindex_vault(vault.vault_path)
        try:
            vault.rebuild_task_status_links(indexer)
        except OSError:
            pass
        # Tags from all imported notes go into tag_groups.json at once; the tag pages are rebuilt once.
        try:
            tag_groups = vault.register_tags(writer.tag_entries(), indexer)
        except (OSError, ValueError):
            logger.exception("Imported tags could not be registered")
            tag_groups = vault.sync_tag_groups_with_index(indexer)
        graph_status = service.rebuild_graph_projection(vault)
        response = {
            "import": result,
            "indexed": indexed,
            "counts": service.counts(indexer),
            "tagGroups": tag_groups,
            "groups": vault.list_note_groups(),
            "graphStatus": graph_status,
        }
        service.state.imports.update(
            phase="Import abgeschlossen.",
            processed=result.get("importedNotes", 0),
            total=max(result.get("importedNotes", 0), 1),
            done=True,
            result=response,
        )
        return response
