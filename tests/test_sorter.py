import os
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

from chorekit.categories import get_category
from chorekit.sorter import LOG_NAME, sort_folder, undo_last_sort


def quiet(*_args, **_kwargs):
    pass


def make_files(folder: Path, names):
    for name in names:
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")


class SorterTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_get_category(self):
        self.assertEqual(get_category(".JPG"), "Images")
        self.assertEqual(get_category(".py"), "Code")
        self.assertEqual(get_category(".unknown"), "Others")
        self.assertEqual(get_category(""), "Others")

    def test_sort_by_type(self):
        make_files(self.folder, ["a.pdf", "b.jpg", "c.mp3", "d.xyz"])
        stats, moves = sort_folder(self.folder, log=quiet)
        self.assertEqual(stats, {"Documents": 1, "Images": 1, "Audio": 1, "Others": 1})
        self.assertTrue((self.folder / "Documents" / "a.pdf").exists())
        self.assertTrue((self.folder / "Others" / "d.xyz").exists())
        self.assertFalse((self.folder / "a.pdf").exists())
        self.assertEqual(len(moves), 4)

    def test_dry_run_moves_nothing(self):
        make_files(self.folder, ["a.pdf"])
        stats, moves = sort_folder(self.folder, dry_run=True, log=quiet)
        self.assertEqual(stats, {"Documents": 1})
        self.assertEqual(moves, [])
        self.assertTrue((self.folder / "a.pdf").exists())
        self.assertFalse((self.folder / "Documents").exists())
        self.assertFalse((self.folder / LOG_NAME).exists())

    def test_name_collision_gets_suffix(self):
        make_files(self.folder, ["a.pdf", "Documents/a.pdf"])
        sort_folder(self.folder, log=quiet)
        self.assertTrue((self.folder / "Documents" / "a.pdf").exists())
        self.assertTrue((self.folder / "Documents" / "a_1.pdf").exists())

    def test_subfolders_skipped_without_recursive(self):
        make_files(self.folder, ["top.pdf", "nested/deep.pdf"])
        sort_folder(self.folder, log=quiet)
        self.assertTrue((self.folder / "nested" / "deep.pdf").exists())

    def test_recursive_sorts_nested_files(self):
        make_files(self.folder, ["top.pdf", "nested/deep.jpg"])
        stats, _ = sort_folder(self.folder, recursive=True, log=quiet)
        self.assertEqual(stats, {"Documents": 1, "Images": 1})
        self.assertTrue((self.folder / "Images" / "deep.jpg").exists())

    def test_recursive_skips_already_sorted_folders(self):
        make_files(self.folder, ["Images/old.jpg", "new.jpg"])
        stats, _ = sort_folder(self.folder, recursive=True, log=quiet)
        self.assertEqual(stats, {"Images": 1})
        self.assertTrue((self.folder / "Images" / "old.jpg").exists())

    def test_recursive_skips_sorted_buckets_below_nested_folders(self):
        make_files(self.folder, ["project/Images/already-sorted.jpg", "project/new.jpg"])
        stats, moves = sort_folder(self.folder, recursive=True, log=quiet)
        self.assertEqual(stats, {"Images": 1})
        self.assertEqual(len(moves), 1)
        self.assertTrue((self.folder / "project" / "Images" / "already-sorted.jpg").exists())
        self.assertTrue((self.folder / "Images" / "new.jpg").exists())

    def test_sort_by_month(self):
        make_files(self.folder, ["a.pdf"])
        stamp = time.mktime((2026, 3, 15, 12, 0, 0, 0, 0, -1))
        os.utime(self.folder / "a.pdf", (stamp, stamp))
        stats, _ = sort_folder(self.folder, by="month", log=quiet)
        self.assertEqual(stats, {"2026-03": 1})
        self.assertTrue((self.folder / "2026-03" / "a.pdf").exists())

    def test_unrepresentable_file_timestamp_is_skipped_without_aborting_sort(self):
        make_files(self.folder, ["bad.pdf", "good.jpg"])
        with mock.patch(
            "chorekit.sorter._bucket_name",
            side_effect=[OverflowError("timestamp out of range"), "Images"],
        ):
            stats, moves = sort_folder(self.folder, log=quiet)

        self.assertEqual(stats, {"Images": 1})
        self.assertEqual(len(moves), 1)
        self.assertTrue((self.folder / "bad.pdf").exists())
        self.assertTrue((self.folder / "Images" / "good.jpg").exists())

    def test_unknown_mode_raises(self):
        with self.assertRaises(ValueError):
            sort_folder(self.folder, by="color", log=quiet)

    def test_undo_restores_files_and_removes_empty_folders(self):
        make_files(self.folder, ["a.pdf", "b.jpg", "nested/c.mp3"])
        sort_folder(self.folder, recursive=True, log=quiet)
        restored, skipped = undo_last_sort(self.folder, log=quiet)
        self.assertEqual((restored, skipped), (3, 0))
        self.assertTrue((self.folder / "a.pdf").exists())
        self.assertTrue((self.folder / "nested" / "c.mp3").exists())
        self.assertFalse((self.folder / "Documents").exists())
        self.assertFalse((self.folder / LOG_NAME).exists())

    def test_undo_skips_when_original_place_is_taken(self):
        make_files(self.folder, ["a.pdf"])
        sort_folder(self.folder, log=quiet)
        make_files(self.folder, ["a.pdf"])
        restored, skipped = undo_last_sort(self.folder, log=quiet)
        self.assertEqual((restored, skipped), (0, 1))
        self.assertTrue((self.folder / "Documents" / "a.pdf").exists())
        self.assertTrue((self.folder / LOG_NAME).exists())

    def test_undo_without_log_raises(self):
        with self.assertRaises(FileNotFoundError):
            undo_last_sort(self.folder, log=quiet)


    def test_existing_undo_journal_prevents_overwriting_history(self):
        make_files(self.folder, ["first.pdf"])
        sort_folder(self.folder, log=quiet)
        journal_before = (self.folder / LOG_NAME).read_text(encoding="utf-8")
        make_files(self.folder, ["second.pdf"])

        with self.assertRaises(FileExistsError):
            sort_folder(self.folder, log=quiet)

        self.assertTrue((self.folder / "second.pdf").exists())
        self.assertEqual((self.folder / LOG_NAME).read_text(encoding="utf-8"), journal_before)

    def test_undo_rejects_symlinked_parent_inside_root(self):
        (self.folder / "Documents").mkdir()
        (self.folder / "Documents" / "sentinel.txt").write_text("keep", encoding="utf-8")
        (self.folder / "alias").symlink_to("Documents", target_is_directory=True)
        (self.folder / LOG_NAME).write_text(
            '[{"from":"original.txt","to":"alias/sentinel.txt","state":"moved"}]',
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "symlinked parent"):
            undo_last_sort(self.folder, log=quiet)
        self.assertEqual(
            (self.folder / "Documents" / "sentinel.txt").read_text(encoding="utf-8"),
            "keep",
        )

    def test_undo_rejects_duplicate_journal_keys_without_moving_files(self):
        target = self.folder / "Documents" / "a.pdf"
        target.parent.mkdir()
        target.write_text("payload", encoding="utf-8")
        (self.folder / LOG_NAME).write_text(
            '[{"from":"a.pdf","from":"renamed.pdf","to":"Documents/a.pdf","state":"moved"}]',
            encoding="utf-8",
        )

        with self.assertRaisesRegex(ValueError, "duplicate journal key"):
            undo_last_sort(self.folder, log=quiet)

        self.assertEqual(target.read_text(encoding="utf-8"), "payload")
        self.assertFalse((self.folder / "a.pdf").exists())
        self.assertTrue((self.folder / LOG_NAME).exists())

    def test_undo_rejects_path_traversal_in_journal(self):
        outside = self.folder.parent / "chorekit-outside-sentinel.txt"
        outside.write_text("keep", encoding="utf-8")
        (self.folder / LOG_NAME).write_text(
            '[{"from":"../chorekit-outside-sentinel.txt","to":"Documents/sentinel.txt","state":"moved"}]',
            encoding="utf-8",
        )

        with self.assertRaises(ValueError):
            undo_last_sort(self.folder, log=quiet)

        self.assertEqual(outside.read_text(encoding="utf-8"), "keep")
        outside.unlink()

    def test_undo_recovers_move_completed_before_journal_state_update(self):
        target_dir = self.folder / "Documents"
        target_dir.mkdir()
        (target_dir / "a.pdf").write_text("payload", encoding="utf-8")
        (self.folder / LOG_NAME).write_text(
            '[{"from":"a.pdf","to":"Documents/a.pdf","state":"planned"}]',
            encoding="utf-8",
        )

        restored, skipped = undo_last_sort(self.folder, log=quiet)

        self.assertEqual((restored, skipped), (1, 0))
        self.assertTrue((self.folder / "a.pdf").exists())
        self.assertFalse((self.folder / LOG_NAME).exists())

    def test_undo_ignores_plan_entries_that_were_never_moved(self):
        (self.folder / LOG_NAME).write_text(
            '[{"from":"a.pdf","to":"Documents/a.pdf","state":"planned"}]',
            encoding="utf-8",
        )

        restored, skipped = undo_last_sort(self.folder, log=quiet)

        self.assertEqual((restored, skipped), (0, 0))
        self.assertFalse((self.folder / LOG_NAME).exists())

    def test_sort_does_not_follow_bucket_symlinks(self):
        outside = self.folder.parent / "chorekit-outside-bucket"
        outside.mkdir()
        (self.folder / "a.pdf").write_text("payload", encoding="utf-8")
        try:
            os.symlink(outside, self.folder / "Documents", target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("directory symlinks are unavailable on this platform")

        stats, moves = sort_folder(self.folder, log=quiet)

        self.assertEqual(stats, {})
        self.assertEqual(moves, [])
        self.assertTrue((self.folder / "a.pdf").exists())
        self.assertFalse(any(outside.iterdir()))
        (self.folder / "Documents").unlink()
        outside.rmdir()


if __name__ == "__main__":
    unittest.main()
