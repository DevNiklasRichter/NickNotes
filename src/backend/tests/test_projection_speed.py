"""Schnelle Wege muessen dasselbe Ergebnis liefern wie ein vollstaendiger Neuaufbau."""
from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path

from src.backend.application_services import BackendApiService
from src.backend.commands import NoteCreateRequest, NoteFileRenameRequest, NoteSaveRequest, VaultCreateRequest, VaultOpenRequest
from src.backend.nicknotes_backend.graph_index import build_graph_index
from src.backend.nicknotes_backend.graph_storage import read_graph_index
from src.backend.nicknotes_backend.markdown_io import dump_markdown, parse_markdown
from src.backend.nicknotes_backend.markdown_syntax import link_mention_filter, prose_text, transform_prose


class IncrementalGraphTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.service = BackendApiService()
        self.addCleanup(self.service.state.dispose_session)
        self.service.create_vault(VaultCreateRequest(parentPath=temp.name, name="Tempo"))
        self.vault = self.service.state.vault

    def add(self, title: str, text: str = "") -> Path:
        path = Path(self.service.add_note(NoteCreateRequest(groupKey="", title=title))["notePath"])
        return self.save(path, body=text) if text else path

    def save(self, path: Path, body: str | None = None, **meta) -> Path:
        old_meta, old_body = parse_markdown(path)
        content = dump_markdown({**old_meta, **meta}, old_body if body is None else body)
        revision = hashlib.sha256(path.read_bytes()).hexdigest()
        return Path(self.service.save_note_content(NoteSaveRequest(path=str(path), content=content, expectedRevision=revision))["path"])

    def assert_graph_is_current(self) -> None:
        def shape(index):
            return (
                {path: (entry.id, entry.type, entry.title, entry.tags, entry.links) for path, entry in index.files.items()},
                [(node.id, node.type, node.label, node.path) for node in index.nodes],
                [(edge.id, edge.source, edge.target, edge.weight) for edge in index.edges],
                sorted((item.type, item.path or "", item.target or "", item.tag or "") for item in index.diagnostics),
            )
        self.assertEqual(
            shape(read_graph_index(self.vault.graph_index_path)),
            shape(build_graph_index(self.vault.vault_path, self.vault.read_tag_groups())),
        )

    def test_changed_links_and_tags(self) -> None:
        self.add("Ziel")
        source = self.add("Quelle", "Siehe [[Ziel]] und [[Fehlt]] {tag:thema/alt}")
        self.assert_graph_is_current()
        self.save(source, body="Nur noch [[Fehlt]] {tag:thema/neu}")
        self.assert_graph_is_current()

    def test_a_new_title_keeps_links_of_other_notes(self) -> None:
        target = self.add("Ziel")
        source = self.add("Quelle", "Siehe [[Ziel]].")
        renamed = self.save(target, title="Neuer Name")
        self.assertNotEqual(renamed.name, target.name)
        self.assertIn(f"[[{renamed.stem}]]", source.read_text(encoding="utf-8"))
        self.assert_graph_is_current()

    def test_renaming_a_note_with_many_backlinks(self) -> None:
        target = self.add("Ziel")
        for number in range(12):
            self.add(f"Quelle {number}", "Siehe [[Ziel]].")
        result = self.service.rename_note(NoteFileRenameRequest(path=str(target), newName="Anders"))
        self.assertEqual(result["linkRewrite"]["updated"], 12)
        self.assert_graph_is_current()

    def test_orphan_tags_disappear_after_a_batch(self) -> None:
        note = self.add("Notiz", "{tag:thema/alt}")
        indexer = self.service.state.indexer
        self.assertIn("alt", [tag["slug"] for tag in indexer.get_all_tags()])
        note.write_text(note.read_text(encoding="utf-8").replace("thema/alt", "thema/neu").replace("thema:alt", "thema:neu"), encoding="utf-8")
        path = self.vault.vault_path
        self.service.state.dispose_session()
        self.service.open_vault(VaultOpenRequest(path=str(path)))
        slugs = [tag["slug"] for tag in self.service.state.indexer.get_all_tags()]
        self.assertIn("neu", slugs)
        self.assertNotIn("alt", slugs)

    def test_only_changed_tag_pages_are_written(self) -> None:
        indexer = self.service.state.indexer
        self.vault.register_tags([("thema", "Thema", "eins", "Eins"), ("thema", "Thema", "zwei", "Zwei")], indexer)
        note = self.add("Notiz", "{tag:thema/eins}")
        root = self.vault.tag_root_path
        stale = root / "alt" / "weg" / "overview.md"
        stale.parent.mkdir(parents=True)
        stale.write_text("alt", encoding="utf-8")

        def written() -> dict[str, int]:
            return {path.relative_to(root).as_posix(): path.stat().st_mtime_ns for path in root.rglob("*") if path.is_file()}
        before = written()
        self.save(note, title="Neuer Titel")
        after = written()
        self.assertEqual(set(after), {"thema/eins/overview.md", "thema/zwei/overview.md"})
        self.assertFalse((root / "alt").exists())
        self.assertEqual(after["thema/zwei/overview.md"], before["thema/zwei/overview.md"])
        self.assertIn("Neuer Titel", (root / "thema" / "eins" / "overview.md").read_text(encoding="utf-8"))


class LinkMentionFilterTests(unittest.TestCase):
    def test_every_way_to_write_a_link_passes(self) -> None:
        may_link = link_mention_filter(["projekte/große reise"])
        for text in (
            "[[Projekte/Große Reise]]",
            "[[projekte/GROSSE REISE|x]] [[Projekte/große reise.md#Ziel]]",
            "[Reise](../Projekte/Gro%C3%9Fe%20Reise.md)",
            "[Reise](<../Projekte/Große Reise.md>)",
            "---\nrelated:\n- Projekte/Große\n  Reise\n---\n",
            '---\nrelated: ["Projekte/Gro\\xDFe Reise"]\n---\n',
        ):
            self.assertTrue(may_link(text), text)
        self.assertFalse(may_link("Eine Reise ohne den anderen Namen."))
        self.assertFalse(may_link("Ein Text über etwas ganz anderes, 100 % ohne Verweis."))

    def test_many_targets_and_targets_without_words(self) -> None:
        many = link_mention_filter([f"ordner/notiz {number:03}" for number in range(20)])
        self.assertTrue(many("[[Ordner/Notiz 007]]"))
        self.assertFalse(many("[[Ordner/Liste 07]]"))
        self.assertTrue(link_mention_filter(["οδος"])("[x](ΟΔΟΣ.md)"))
        self.assertTrue(link_mention_filter(["ordner/!!!"])("irgendetwas"))


class ProseTests(unittest.TestCase):
    def test_code_stays_untouched(self) -> None:
        body = "Text a\n```\na\n~~~\n```\n~~~\na\n~~~\nText `a` a\n\\`a\\`\n"
        self.assertEqual(
            transform_prose(body, lambda part: part.replace("a", "X")),
            "Text X\n```\na\n~~~\n```\n~~~\na\n~~~\nText `a` X\n\\`X\\`\n",
        )
        self.assertEqual(prose_text("Ohne Code\nzweite Zeile\n"), "Ohne Code\nzweite Zeile\n")
        self.assertEqual(prose_text("Mit `Code` hier\n"), "Mit  hier\n")


if __name__ == "__main__":
    unittest.main()
