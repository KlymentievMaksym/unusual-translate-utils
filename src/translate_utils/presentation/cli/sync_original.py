from __future__ import annotations

from pathlib import Path

from translate_utils.core.exceptions import FileError
from translate_utils.infrastructure.filesystem.io import read_renpy_file, write_renpy_file
from translate_utils.infrastructure.filesystem.path import initialize_config
from translate_utils.infrastructure.logging.logger import get_logger, setup_logging
from translate_utils.infrastructure.parsing.renpy.original_parser import (
    parse_original_dialogue_lines,
    parse_original_string_positions,
)
from translate_utils.presentation.cli.args import sync_original_parse_args
from translate_utils.services.sync_service import SyncService

LOGGER = get_logger("SyncOriginal")


def _resolve_file_pairs(tl_target: Path, orig_target: Path) -> list[tuple[Path, Path]]:
    pairs: list[tuple[Path, Path]] = []

    if tl_target.is_file() and orig_target.is_file():
        return [(tl_target, orig_target)]

    if tl_target.is_file() and orig_target.is_dir():
        direct = orig_target / tl_target.name
        if direct.is_file():
            return [(tl_target, direct)]
        matches = sorted(orig_target.rglob(tl_target.name))
        if len(matches) == 1:
            return [(tl_target, matches[0])]
        if len(matches) > 1:
            LOGGER.warning(
                f"Ambiguous original match for {tl_target.name} in {orig_target}: "
                f"{[str(m) for m in matches]}"
            )
            return []
        LOGGER.warning(f"Original file not found for {tl_target.name} in {orig_target}")
        return []

    if tl_target.is_dir() and orig_target.is_dir():
        tl_files = sorted(f for f in tl_target.rglob("*.rpy") if f.is_file())
        for tl_file in tl_files:
            rel_path = tl_file.relative_to(tl_target)
            orig_file = orig_target / rel_path
            if orig_file.is_file():
                pairs.append((tl_file, orig_file))
            else:
                LOGGER.warning(f"Skipped {rel_path}: no matching file in {orig_target}")
        return pairs

    LOGGER.error(
        f"Invalid path combination: translation='{tl_target}', original='{orig_target}'. "
        "Provide either two files, two directories, or a translation file and original directory."
    )
    return []


def sync_original() -> None:
    args = sync_original_parse_args()
    config = initialize_config()
    setup_logging("SyncOriginal", config.paths.common_logs_dir)

    tl_target = Path(args.translation_target)
    orig_target = Path(args.original_target)

    if not tl_target.exists():
        LOGGER.error(f"Translation target does not exist: {tl_target}")
        return
    if not orig_target.exists():
        LOGGER.error(f"Original target does not exist: {orig_target}")
        return

    pairs = _resolve_file_pairs(tl_target, orig_target)
    if not pairs:
        LOGGER.info("No matching file pairs found to sync.")
        return

    sync_service = SyncService(
        file_reader=read_renpy_file,
        file_writer=write_renpy_file,
        parse_original_dialogues=parse_original_dialogue_lines,
        parse_original_strings=parse_original_string_positions,
    )

    total_modified = 0
    total_positions = 0
    total_suffixes = 0
    total_conflicts = 0
    total_str_positions = 0

    for tl_file, orig_file in pairs:
        try:
            stats = sync_service.sync_file(tl_file, orig_file, dry_run=args.dry_run)
        except FileError as e:
            LOGGER.error(f"Skipped {tl_file} due to file error: {e}")
            continue
        except Exception as e:
            LOGGER.critical(f"Unexpected error syncing {tl_file}: {e}", exc_info=True)
            continue

        if stats.file_modified:
            total_modified += 1
            total_positions += stats.positions_updated
            total_suffixes += stats.suffixes_added
            total_conflicts += stats.conflicts
            total_str_positions += stats.string_positions_updated
            prefix = "[DRY-RUN] Would sync" if args.dry_run else "Synced"
            LOGGER.info(
                f"{prefix} {tl_file}: "
                f"matched={stats.dialogues_matched}, "
                f"unmatched={stats.dialogues_unmatched}, "
                f"pos={stats.positions_updated}, "
                f"str_pos={stats.string_positions_updated}, "
                f"suffixes_added={stats.suffixes_added}, "
                f"conflicts={stats.conflicts}"
            )
        else:
            LOGGER.info(
                f"No changes for {tl_file} "
                f"(matched={stats.dialogues_matched}, unmatched={stats.dialogues_unmatched})"
            )

    action = "Would modify" if args.dry_run else "Modified"
    LOGGER.info(
        f"Done. {action} {total_modified}/{len(pairs)} file(s): "
        f"dlg_pos={total_positions}, str_pos={total_str_positions}, "
        f"suffixes_added={total_suffixes}, conflicts={total_conflicts}"
    )


if __name__ == "__main__":
    sync_original()
