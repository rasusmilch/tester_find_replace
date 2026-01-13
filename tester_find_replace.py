r'''
Search-and-replace in all files matching a basename pattern.

Example:
  Given basename "9007-6849-011", this script targets files matching:
    9007-6849-011*
  and replaces all occurrences of "CN8-" with "CN9-" inside those files.

Edits are done in binary mode to preserve exact line endings and trailing newlines.
'''

from __future__ import annotations

import argparse
import os
import shutil
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


@dataclass(frozen=True)
class ReplaceResult:
    file_path: Path
    matches_found: int
    changed: bool


def _iter_target_files(root_dir: Path, basename: str, recursive: bool) -> Iterable[Path]:
    """Finds files in root_dir whose names start with basename.

    @param root_dir: Directory to search.
    @param basename: Filename prefix used to select files (basename*).
    @param recursive: If True, search recursively under root_dir.
    @return: Iterable of file paths that match and are regular files.
    """
    pattern = f"{basename}*"
    candidates = root_dir.rglob(pattern) if recursive else root_dir.glob(pattern)
    for candidate_path in candidates:
        if candidate_path.is_file():
            yield candidate_path


def _replace_in_file(
    file_path: Path,
    find_bytes: bytes,
    replace_bytes: bytes,
    dry_run: bool,
    create_backup: bool,
    overwrite_backup: bool,
) -> ReplaceResult:
    """Replaces all occurrences of find_bytes with replace_bytes in file_path.

    @param file_path: Path to the file to edit in place.
    @param find_bytes: Byte sequence to search for.
    @param replace_bytes: Byte sequence to replace matches with.
    @param dry_run: If True, do not modify the file.
    @param create_backup: If True, create a .bak copy before modifying.
    @param overwrite_backup: If True, allow overwriting an existing .bak file.
    @return: ReplaceResult containing match count and whether a change would occur.
    """
    original_bytes = file_path.read_bytes()
    matches_found = original_bytes.count(find_bytes)
    if matches_found == 0:
        return ReplaceResult(file_path=file_path, matches_found=0, changed=False)

    updated_bytes = original_bytes.replace(find_bytes, replace_bytes)
    if updated_bytes == original_bytes:
        return ReplaceResult(file_path=file_path, matches_found=matches_found, changed=False)

    if dry_run:
        return ReplaceResult(file_path=file_path, matches_found=matches_found, changed=True)

    if create_backup:
        backup_path = file_path.with_name(file_path.name + ".bak")
        if backup_path.exists() and not overwrite_backup:
            raise FileExistsError(
                f"Backup already exists and --overwrite-backup not set: {backup_path}"
            )
        shutil.copy2(file_path, backup_path)

    temp_path = file_path.with_name(f"{file_path.name}.tmp.{uuid.uuid4().hex}")
    try:
        with open(temp_path, "wb") as output_file:
            output_file.write(updated_bytes)
            output_file.flush()
            os.fsync(output_file.fileno())

        # Preserve permissions/timestamps from the original file.
        shutil.copystat(file_path, temp_path)

        # Atomic replace on the same filesystem.
        os.replace(temp_path, file_path)
    finally:
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass

    return ReplaceResult(file_path=file_path, matches_found=matches_found, changed=True)


def _build_arg_parser() -> argparse.ArgumentParser:
    """Builds the CLI argument parser.

    @return: Configured ArgumentParser instance.
    """
    parser = argparse.ArgumentParser(
        description=(
            "Search and replace a string in all files matching <basename>* "
            "within a directory."
        )
    )
    parser.add_argument(
        "--dir",
        dest="root_dir",
        type=Path,
        default=Path.cwd(),
        help="Directory to search (default: current working directory).",
    )
    parser.add_argument(
        "--basename",
        required=True,
        help="Base filename prefix; targets all files matching <basename>*.",
    )
    parser.add_argument(
        "--find",
        required=True,
        help="String to find (interpreted as text and encoded before matching).",
    )
    parser.add_argument(
        "--replace",
        required=True,
        help="Replacement string (interpreted as text and encoded before replacing).",
    )
    parser.add_argument(
        "--encoding",
        default="utf-8",
        help="Encoding used to convert --find/--replace to bytes (default: utf-8).",
    )
    parser.add_argument(
        "--recursive",
        action="store_true",
        help="Search recursively under --dir.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would change without modifying any files.",
    )
    parser.add_argument(
        "--backup",
        action="store_true",
        help="Create a .bak copy of each file before modifying.",
    )
    parser.add_argument(
        "--overwrite-backup",
        action="store_true",
        help="Allow overwriting an existing .bak file (only with --backup).",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Only print errors and the final summary.",
    )
    return parser


def main() -> int:
    """Program entry point.

    @return: Process exit code (0 on success, non-zero on error).
    """
    parser = _build_arg_parser()
    args = parser.parse_args()

    root_dir: Path = args.root_dir
    if not root_dir.exists() or not root_dir.is_dir():
        print(f"ERROR: --dir is not a directory: {root_dir}", file=sys.stderr)
        return 2

    if args.find == "":
        print("ERROR: --find must be non-empty.", file=sys.stderr)
        return 2

    if args.backup is False and args.overwrite_backup:
        print("ERROR: --overwrite-backup requires --backup.", file=sys.stderr)
        return 2

    try:
        find_bytes = args.find.encode(args.encoding)
        replace_bytes = args.replace.encode(args.encoding)
    except UnicodeEncodeError as encode_error:
        print(f"ERROR: Encoding failed: {encode_error}", file=sys.stderr)
        return 2

    target_files = list(_iter_target_files(root_dir, args.basename, args.recursive))
    if not target_files:
        if not args.quiet:
            print(f"No files matched pattern: {args.basename}* in {root_dir}")
        return 0

    total_files_scanned = 0
    total_files_changed = 0
    total_matches = 0

    for file_path in target_files:
        total_files_scanned += 1
        try:
            result = _replace_in_file(
                file_path=file_path,
                find_bytes=find_bytes,
                replace_bytes=replace_bytes,
                dry_run=args.dry_run,
                create_backup=args.backup,
                overwrite_backup=args.overwrite_backup,
            )
        except Exception as error:  # pylint: disable=broad-exception-caught
            print(f"ERROR: {file_path}: {error}", file=sys.stderr)
            continue

        if result.matches_found > 0:
            total_matches += result.matches_found

        if result.changed:
            total_files_changed += 1
            if not args.quiet:
                action = "WOULD CHANGE" if args.dry_run else "CHANGED"
                print(f"{action}: {result.file_path} (matches: {result.matches_found})")
        else:
            if not args.quiet:
                print(f"OK: {result.file_path} (matches: {result.matches_found})")

    if not args.quiet:
        mode_text = "Dry run" if args.dry_run else "Completed"
        print(
            f"\n{mode_text}: scanned={total_files_scanned}, "
            f"files_changed={total_files_changed}, total_matches={total_matches}"
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
