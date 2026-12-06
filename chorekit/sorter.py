"""Sort files into category folders with a recoverable, validated undo journal."""

import json
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath

from chorekit.categories import CATEGORY_FOLDERS, get_category

LOG_NAME = ".chorekit_moves.json"


class _DuplicateJournalKey(ValueError):
    """Raised when a journal object repeats a field name."""


def _unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateJournalKey(f"duplicate journal key: {key!r}")
        result[key] = value
    return result


def unique_target_path(target_dir: Path, filename: str, reserved: set[Path] | None = None) -> Path:
    """Choose a destination that is neither present nor reserved by this run."""
    reserved = reserved or set()
    target_path = target_dir / filename
    if not target_path.exists() and not target_path.is_symlink() and target_path not in reserved:
        return target_path

    stem = target_path.stem
    suffix = target_path.suffix
    counter = 1
    while True:
        candidate = target_dir / f"{stem}_{counter}{suffix}"
        if not candidate.exists() and not candidate.is_symlink() and candidate not in reserved:
            return candidate
        counter += 1


def _is_sorted_folder_name(name: str) -> bool:
    return name in CATEGORY_FOLDERS or (
        len(name) == 7 and name[4] == "-" and name[:4].isdigit() and name[5:].isdigit()
    )


def _iter_files(folder: Path, recursive: bool):
    """Yield files to sort, excluding the tool's own journal and sorted buckets."""
    if not recursive:
        for item in sorted(folder.iterdir()):
            if item.is_file() and item.name != LOG_NAME:
                yield item
        return

    for item in sorted(folder.rglob("*")):
        if not item.is_file() or item.name == LOG_NAME:
            continue
        relative = item.relative_to(folder)
        # A sorted bucket can appear below an arbitrary user folder too.
        # Skip files inside any bucket, not only buckets directly under root.
        if any(_is_sorted_folder_name(part) for part in relative.parts[:-1]):
            continue
        yield item


def _bucket_name(item: Path, by: str) -> str:
    if by == "month":
        return datetime.fromtimestamp(item.stat().st_mtime).strftime("%Y-%m")
    return get_category(item.suffix)


def _write_journal(folder: Path, moves: list[dict]) -> None:
    """Atomically replace the undo journal so it is never left as partial JSON."""
    fd, temporary_name = tempfile.mkstemp(prefix=f".{LOG_NAME}.", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(moves, stream, indent=2, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, folder / LOG_NAME)
    except BaseException:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
        raise


def _safe_journal_path(root: Path, raw: object) -> Path:
    """Resolve a journal path while rejecting traversal and symlinked parents."""
    if not isinstance(raw, str) or not raw:
        raise ValueError("Undo journal contains an empty or non-string path")

    normalized = raw.replace("\\", "/")
    posix = PurePosixPath(normalized)
    windows = PureWindowsPath(raw)
    if posix.is_absolute() or windows.is_absolute() or windows.drive:
        raise ValueError(f"Undo journal path must be relative: {raw!r}")
    if not posix.parts or any(part in ("..", ".") for part in posix.parts):
        raise ValueError(f"Unsafe path in undo journal: {raw!r}")
    if LOG_NAME in posix.parts:
        raise ValueError("Undo journal cannot refer to its own manifest")

    resolved_root = root.resolve(strict=True)
    candidate = resolved_root
    for part in posix.parts[:-1]:
        candidate = candidate / part
        if candidate.is_symlink():
            raise ValueError(f"Undo journal path contains a symlinked parent: {raw!r}")
        if candidate.exists() and not candidate.is_dir():
            raise ValueError(f"Undo journal path has a non-directory parent: {raw!r}")
    candidate = candidate / posix.parts[-1]
    resolved_parent = candidate.parent.resolve(strict=False)
    if resolved_parent != resolved_root and resolved_root not in resolved_parent.parents:
        raise ValueError(f"Undo journal path escapes the selected folder: {raw!r}")
    return candidate


def sort_folder(
    folder: Path,
    dry_run: bool = False,
    recursive: bool = False,
    by: str = "type",
    log=print,
):
    """Sort files and return (stats, completed_moves).

    A journal is written before the first move and atomically updated after
    every successful move. If the process is interrupted, undo can distinguish
    files that were moved from entries that were only planned.
    """
    if by not in ("type", "month"):
        raise ValueError(f"Unknown sort mode: {by}")
    folder = folder.resolve(strict=True)
    if not folder.is_dir():
        raise NotADirectoryError(folder)

    items = list(_iter_files(folder, recursive))
    journal_path = folder / LOG_NAME
    if not dry_run and items and (journal_path.exists() or journal_path.is_symlink()):
        raise FileExistsError(
            f"An undo journal already exists in {folder}. Run 'chorekit undo' before sorting again."
        )

    planned: list[dict] = []
    reserved: set[Path] = set()
    predicted: dict[str, int] = {}
    for item in items:
        try:
            bucket = _bucket_name(item, by)
        except (OSError, OverflowError, ValueError) as error:
            log(f"Could not inspect {item.name}: {error}")
            continue
        target_dir = folder / bucket
        if target_dir.is_symlink() or (target_dir.exists() and not target_dir.is_dir()):
            log(f"Could not create bucket {bucket}: destination is not a real directory")
            continue
        target_path = unique_target_path(target_dir, item.name, reserved)
        reserved.add(target_path)
        planned.append({
            "from": item.relative_to(folder).as_posix(),
            "to": target_path.relative_to(folder).as_posix(),
            "state": "planned",
        })
        predicted[bucket] = predicted.get(bucket, 0) + 1

    if dry_run:
        for move in planned:
            log(f"[dry-run] {move['from']} -> {move['to']}")
        return predicted, []

    if not planned:
        return {}, []

    _write_journal(folder, planned)
    stats: dict[str, int] = {}
    completed: list[dict] = []

    for move in planned:
        source = folder / move["from"]
        target = folder / move["to"]
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists() or target.is_symlink():
                replacement = unique_target_path(target.parent, source.name, reserved)
                reserved.add(replacement)
                move["to"] = replacement.relative_to(folder).as_posix()
                target = replacement
                _write_journal(folder, planned)
            shutil.move(str(source), str(target))
        except OSError as error:
            move["state"] = "failed"
            log(f"Could not move {move['from']}: {error}")
            _write_journal(folder, planned)
            continue

        move["state"] = "moved"
        _write_journal(folder, planned)
        completed.append({"from": move["from"], "to": move["to"]})
        bucket = target.parent.name
        stats[bucket] = stats.get(bucket, 0) + 1
        log(f"{move['from']} -> {move['to']}")

    if not completed and not any(
        (folder / move["to"]).exists() or (folder / move["to"]).is_symlink()
        for move in planned
    ):
        journal_path.unlink(missing_ok=True)
    return stats, completed


def undo_last_sort(folder: Path, log=print):
    """Restore the last sort, safely ignoring entries that were never moved."""
    folder = folder.resolve(strict=True)
    if not folder.is_dir():
        raise NotADirectoryError(folder)
    log_path = folder / LOG_NAME
    if log_path.is_symlink():
        raise ValueError("Undo journal must not be a symlink")
    if not log_path.is_file():
        raise FileNotFoundError(f"No undo log found in {folder}")

    try:
        moves = json.loads(
            log_path.read_text(encoding="utf-8"),
            object_pairs_hook=_unique_json_object,
        )
    except (OSError, ValueError) as error:
        raise ValueError(f"Cannot read undo journal: {error}") from error
    if not isinstance(moves, list):
        raise ValueError("Undo journal must contain a list of moves")

    validated = []
    for move in moves:
        if not isinstance(move, dict) or "from" not in move or "to" not in move:
            raise ValueError("Undo journal contains an invalid move entry")
        current = _safe_journal_path(folder, move["to"])
        original = _safe_journal_path(folder, move["from"])
        state = move.get("state", "moved")
        if state not in ("planned", "moved", "failed"):
            raise ValueError(f"Undo journal contains an unknown state: {state!r}")
        validated.append((current, original, state, move))

    restored = 0
    skipped = 0
    for current, original, state, move in reversed(validated):
        current_exists = current.exists() or current.is_symlink()
        if not current_exists:
            if state == "moved":
                log(f"Skipped (file is gone): {move['to']}")
                skipped += 1
            continue
        if not (current.is_file() or current.is_symlink()):
            log(f"Skipped (not a file): {move['to']}")
            skipped += 1
            continue
        if original.exists() or original.is_symlink():
            log(f"Skipped (original place is taken): {move['from']}")
            skipped += 1
            continue

        try:
            original.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(current), str(original))
        except OSError as error:
            log(f"Skipped (restore failed): {move['from']}: {error}")
            skipped += 1
            continue
        log(f"{move['to']} -> {move['from']}")
        restored += 1

    for current, _, _, _ in validated:
        parent = current.parent
        if parent != folder and parent.exists() and parent.is_dir() and not parent.is_symlink():
            try:
                parent.rmdir()
            except OSError:
                pass

    if skipped == 0:
        log_path.unlink(missing_ok=True)
    return restored, skipped
