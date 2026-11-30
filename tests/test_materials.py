"""T-02/T-03 groundwork: history, access, exact content and edit conflicts."""

import unittest
from dataclasses import FrozenInstanceError
from hashlib import sha256
from uuid import uuid4

from agredat.domain import (
    AccessDenied,
    InvalidInput,
    Material,
    MaterialKind,
    Project,
    VersionConflict,
)


class MaterialTests(unittest.TestCase):
    def setUp(self):
        self.owner = uuid4()
        self.other = uuid4()
        self.project = Project(owner_id=self.owner, name="Разработка")
        self.material = Material.create(actor_id=self.owner, title="Идея", text="Исходный текст")

    def revise(self, material=None, **changes):
        material = material or self.material
        current = material.current
        request = {
            "actor_id": self.owner,
            "expected_version_id": current.id,
            "title": current.title,
            "text": current.text,
            "kind": current.kind,
            "comment": current.comment,
            "projects": (),
        }
        request.update(changes)
        return material.revise(**request)

    def test_inbox_has_stable_identity_owner_author_and_utc_time(self):
        self.assertTrue(self.material.is_inbox)
        version = self.material.current
        self.assertEqual(version.material_id, self.material.id)
        self.assertEqual(version.author_id, self.owner)
        self.assertEqual(version.created_at.utcoffset().total_seconds(), 0)

    def test_markdown_original_preserves_whitespace_and_line_endings(self):
        text = "  # Заголовок\r\n\r\nВозможно, добавим.  \r\n"
        material = Material.create(
            actor_id=self.owner, title="Markdown", text=text, kind=MaterialKind.MARKDOWN
        )
        self.assertEqual(material.current.text, text)
        self.assertEqual(material.current.content_hash, sha256(text.encode()).hexdigest())

    def test_revision_preserves_original_and_links_history(self):
        changed = self.revise(text="Исправленный текст")
        self.assertEqual(changed.id, self.material.id)
        self.assertEqual(len(changed.versions), 2)
        self.assertEqual(changed.versions[0].text, "Исходный текст")
        self.assertEqual(changed.current.parent_id, self.material.current.id)
        self.assertEqual(changed.current.number, 2)
        self.assertNotEqual(changed.current.content_hash, self.material.current.content_hash)

    def test_stale_editor_cannot_overwrite_new_revision(self):
        changed = self.revise(text="Новая версия")
        with self.assertRaises(VersionConflict):
            self.revise(changed, expected_version_id=self.material.current.id, text="Устаревшее")
        self.assertEqual(changed.current.text, "Новая версия")

    def test_repeated_save_does_not_create_revision(self):
        self.assertIs(self.revise(), self.material)

    def test_same_content_in_new_context_retains_distinct_revision(self):
        changed = self.revise(comment="Для нового обсуждения", projects=(self.project,))
        self.assertEqual(changed.current.content_hash, self.material.current.content_hash)
        self.assertEqual(len(changed.versions), 2)
        self.assertFalse(changed.is_inbox)

    def test_multiple_project_links_do_not_duplicate_original(self):
        second = Project(owner_id=self.owner, name="Второй проект")
        changed = self.revise(projects=(self.project, second, self.project))
        self.assertEqual(changed.current.project_ids, frozenset((self.project.id, second.id)))
        self.assertEqual(len(changed.versions), 2)

    def test_removing_project_link_returns_to_inbox_and_keeps_history(self):
        linked = self.revise(projects=(self.project,))
        unlinked = self.revise(linked, projects=())
        self.assertTrue(unlinked.is_inbox)
        self.assertEqual(unlinked.versions[1].project_ids, frozenset((self.project.id,)))
        self.assertEqual(unlinked.current.text, self.material.current.text)

    def test_another_owner_cannot_read_or_change_material(self):
        with self.assertRaises(AccessDenied):
            self.material.authorize(self.other)
        with self.assertRaises(AccessDenied):
            self.revise(actor_id=self.other)

    def test_cannot_attach_someone_elses_project(self):
        foreign = Project(owner_id=self.other, name="Чужой")
        with self.assertRaises(AccessDenied):
            self.revise(projects=(foreign,))
        with self.assertRaises(AccessDenied):
            Material.create(actor_id=self.owner, title="Текст", text="Текст", projects=(foreign,))

    def test_invalid_content_is_rejected(self):
        for changes in ({"text": " \r\n"}, {"title": "  "}, {"kind": "pdf"}):
            with self.subTest(changes=changes), self.assertRaises(InvalidInput):
                self.revise(**changes)

    def test_revision_is_immutable(self):
        with self.assertRaises(FrozenInstanceError):
            self.material.current.text = "Затёртый оригинал"

    def test_title_or_format_change_is_tracked_without_changing_content_hash(self):
        changed = self.revise(title="Новое название", kind=MaterialKind.MARKDOWN)
        self.assertEqual(changed.current.content_hash, self.material.current.content_hash)
        self.assertEqual(changed.current.kind, MaterialKind.MARKDOWN)
        self.assertEqual(changed.versions[0].title, "Идея")

    def test_foreign_user_does_not_learn_edit_conflict(self):
        with self.assertRaises(AccessDenied):
            self.revise(actor_id=self.other, expected_version_id=uuid4())


class ProjectTests(unittest.TestCase):
    def test_blank_project_name_is_rejected(self):
        with self.assertRaises(InvalidInput):
            Project(owner_id=uuid4(), name=" \n ")

    def test_project_name_is_normalized_and_access_is_scoped(self):
        owner = uuid4()
        project = Project(owner_id=owner, name="  Проект  ")
        self.assertEqual(project.name, "Проект")
        project.authorize(owner)
        with self.assertRaises(AccessDenied):
            project.authorize(uuid4())


if __name__ == "__main__":
    unittest.main()
