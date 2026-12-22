from pathlib import Path

from translate_utils.core.exceptions import FileError
from translate_utils.core.interfaces import CleanStrategy
from translate_utils.core.replacer_methods import AVAILABLE_METHODS, CleanMethod
from translate_utils.infrastructure.composition.factories import (
    create_default_cleaner,
    create_default_parser,
)
from translate_utils.infrastructure.filesystem.io import read_renpy_file, write_renpy_file
from translate_utils.infrastructure.filesystem.path import initialize_config
from translate_utils.infrastructure.logging.logger import get_logger, setup_logging
from translate_utils.infrastructure.parsing.renpy.parser import RegexDialogueParser
from translate_utils.infrastructure.parsing.renpy.regexes import RE_TRANSLATE_CONFIG
from translate_utils.infrastructure.reporting.compare_reporter import CompareDirsLogReporter
from translate_utils.presentation.cli.args import compare_dirs_parse_args
from translate_utils.services.cleanup_service import CleanupService
from translate_utils.services.compare_service import CompareService
from translate_utils.services.diff_service import ChangeEntry, DialogueSequenceDiff, StringDiff
from translate_utils.services.mappers import build_reverse_lookup
from translate_utils.services.merge_service import MergeService

LOGGER = get_logger("CompareDirs")


def compare_dirs() -> None:
    args = compare_dirs_parse_args()
    config = initialize_config()
    setup_logging("CompareDirs", config.paths.common_logs_dir)

    LOGGER.info("Starting compare process...")

    if not args.is_suitable_clean_method():
        available_methods_str = ", ".join(AVAILABLE_METHODS)
        LOGGER.warning(
            f"Clean method '{args.clean_method}' is not supported. "
            f"Available methods: [{available_methods_str}]. "
            f"Defaulting to '{CleanMethod.ONLY_COMMENT}'..."
        )

    clean_method: CleanStrategy = AVAILABLE_METHODS.get(
        args.clean_method, AVAILABLE_METHODS[CleanMethod.ONLY_COMMENT]
    )

    LOGGER.info(f"Loading and comparing: {args.dirs}...")
    dir1, dir2 = args.dirs
    cleaner = create_default_cleaner()
    parser = create_default_parser()

    clean_service = CleanupService(
        file_reader=read_renpy_file,
        file_parser=RegexDialogueParser(RE_TRANSLATE_CONFIG),
        file_cleaner=cleaner,
        file_writer=lambda filepath, content: None,
        mapper=build_reverse_lookup,
        verbose=False,
    )
    compare_service = CompareService(
        file_reader=read_renpy_file, file_parser=parser, file_cleaner=cleaner
    )
    if args.auto:
        merge_service = MergeService(file_reader=read_renpy_file, file_writer=write_renpy_file)

    compare_results = compare_service.compare_directories(dir1, dir2)

    compare_dirs_reporter = CompareDirsLogReporter(config.paths.compare_logs_dir, write_renpy_file)

    text = (
        f"Added: {compare_results.added}"
        f"\nDeleted: {compare_results.deleted}"
        f"\nIdentical: {compare_results.identical}"
        f"\nChanged: {compare_results.changed}"
    )
    result_file = "_GLOBAL.log"
    log_filepath = config.paths.compare_logs_dir / result_file
    write_renpy_file(filepath=log_filepath, content=text)
    LOGGER.info(f"Saved global results to {log_filepath}")

    for filepath in compare_results.changed:
        LOGGER.info(f"Comparing {filepath}...")
        try:
            clean_results1 = clean_service.clean(
                filepath=Path(dir1) / filepath, clean_method=clean_method
            )
            clean_results2 = clean_service.clean(
                filepath=Path(dir2) / filepath, clean_method=clean_method
            )
            dial_and_str1 = parser(clean_results1.cleaned_text)
            dial_and_str2 = parser(clean_results2.cleaned_text)

            string_diff = StringDiff(
                min_match_threshold=args.match_threshold, minor_threshold=args.minor_threshold
            )
            dialogue_diff = DialogueSequenceDiff(
                min_match_threshold=args.match_threshold, minor_threshold=args.minor_threshold
            )

            old_dialogues = list(dial_and_str1.dialogues.values())
            new_dialogues = list(dial_and_str2.dialogues.values())

            dial_diff = dialogue_diff.compare(old_dialogues, new_dialogues)
            dial_diff.filepath = filepath
            str_diff = string_diff.compare(dial_and_str1.strings, dial_and_str2.strings)
            str_diff.filepath = filepath

            if args.auto:
                target_path = Path(dir2) / filepath
                applied_count = merge_service.apply_unchanged_translations(
                    target_path, dial_diff, str_diff
                )
                if applied_count > 0:
                    LOGGER.info(f"Successfully applied {applied_count} translations to {filepath}")
            compare_dirs_reporter([dial_diff, str_diff])
        except FileError as e:
            LOGGER.error(f"Skipped {filepath} due to file error: {e}")
        except Exception as e:
            LOGGER.critical(f"Unexpected fatal error processing {filepath}: {e}", exc_info=True)


if __name__ == "__main__":
    compare_dirs()
