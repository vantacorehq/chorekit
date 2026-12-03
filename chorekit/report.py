"""Builds a report about a folder: files and size per category, largest files."""

import csv
import io
import json
import errno
import os
import tempfile
from pathlib import Path

from chorekit.categories import get_category
from chorekit.sorter import LOG_NAME


def human_size(num_bytes: int) -> str:
    """1536 -> '1.5 KB'."""
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{int(size)} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def build_report(folder: Path, recursive: bool = False, top: int = 5) -> dict:
    """Collects statistics about the files of a folder."""
    if not isinstance(top, int) or isinstance(top, bool) or top < 0:
        raise ValueError("top must be a non-negative integer")
    folder = Path(folder).expanduser().resolve(strict=True)
    if not folder.is_dir():
        raise NotADirectoryError(folder)
    paths = folder.rglob("*") if recursive else folder.iterdir()
    files = [p for p in paths if p.is_file() and p.name != LOG_NAME]

    per_category: dict = {}
    sizes = []
    for path in files:
        size = path.stat().st_size
        category = get_category(path.suffix)
        entry = per_category.setdefault(category, {"name": category, "files": 0, "bytes": 0})
        entry["files"] += 1
        entry["bytes"] += size
        sizes.append((size, path.relative_to(folder).as_posix()))

    categories = sorted(per_category.values(), key=lambda c: (-c["bytes"], c["name"]))
    largest = [{"path": p, "bytes": s} for s, p in sorted(sizes, key=lambda x: (-x[0], x[1]))[:top]]

    return {
        "folder": str(folder),
        "total_files": len(files),
        "total_bytes": sum(s for s, _ in sizes),
        "categories": categories,
        "largest": largest,
    }


def render_markdown(report: dict) -> str:
    lines = [
        f"# Folder report: {report['folder']}",
        "",
        f"Files: {report['total_files']}, total size: {human_size(report['total_bytes'])}",
        "",
        "| Category | Files | Size |",
        "| --- | ---: | ---: |",
    ]
    for c in report["categories"]:
        lines.append(f"| {c['name']} | {c['files']} | {human_size(c['bytes'])} |")

    if report["largest"]:
        lines += ["", "Largest files:", ""]
        for i, f in enumerate(report["largest"], start=1):
            lines.append(f"{i}. {f['path']} ({human_size(f['bytes'])})")

    return "\n".join(lines) + "\n"


def render_csv(report: dict) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["category", "files", "bytes"])
    for c in report["categories"]:
        writer.writerow([c["name"], c["files"], c["bytes"]])
    return buffer.getvalue()


def render_json(report: dict) -> str:
    return json.dumps(report, indent=2, ensure_ascii=False) + "\n"


def write_report(text: str, output_path: str | Path) -> None:
    """Atomically replace a report file without leaving partial output."""
    output = Path(output_path).expanduser()
    parent = output.parent.resolve(strict=True)
    if not parent.is_dir():
        raise NotADirectoryError(parent)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{output.name}.", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, output)
        if os.name == "posix":
            try:
                directory_fd = os.open(parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            except OSError as error:
                if error.errno not in (errno.EINVAL, errno.ENOTSUP, errno.EBADF):
                    raise
    except BaseException:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
        raise


RENDERERS = {"md": render_markdown, "csv": render_csv, "json": render_json}
