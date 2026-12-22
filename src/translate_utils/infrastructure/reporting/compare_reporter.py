from collections import defaultdict
from pathlib import Path

from translate_utils.core.entities import FileCheckResult, ReplacementEntity, RuleEntity
from translate_utils.core.exceptions import FileError
from translate_utils.core.interfaces import ReportStrategy, WriteStrategy
from translate_utils.infrastructure.logging.logger import get_logger
from translate_utils.infrastructure.reporting.formatters import get_underline_char
from translate_utils.services.cleanup_service import CleanupService
from translate_utils.services.compare_service import DirectoryCompareResult
from translate_utils.services.diff_service import ChangeEntry, DiffResult
from translate_utils.services.merge_service import MergeService

LOGGER = get_logger(__name__)


class CompareDirsLogReporter(ReportStrategy[list[DiffResult]]):
    def __init__(self, output_dir: Path, file_writer: WriteStrategy[str]) -> None:
        self._output_dir = output_dir
        self._file_writer = file_writer

        self._next_line = "\n"
        self._global_separator = "=" * 60 + self._next_line
        self._local_separator = "_" * 30 + self._next_line

    def format_file_result(self, dial_diff: DiffResult, str_diff: DiffResult) -> str:
        filepath = dial_diff.filepath
        text = f"Changed: {filepath}"

        attrs = ["major", "minor", "added", "removed"]
        show_similarity_in = attrs[:2]

        for attr in attrs:
            text += (
                f"\n{self._global_separator}\n{attr.capitalize()} changes: "
                f"{len(getattr(dial_diff, attr)) + len(getattr(str_diff, attr))}"
            )

            dialogues_changes: list[ChangeEntry] = getattr(dial_diff, attr)
            strings_changes: list[ChangeEntry] = getattr(str_diff, attr)

            d_result = "\n".join(
                [
                    (
                        f"\n\tKey: {dialogue.key}"
                        + (
                            f"\n\tSimilarity: {dialogue.similarity:.2f}%"
                            if attr in show_similarity_in
                            else ""
                        )
                        + f"\n\tOld translation: {dialogue.old_translation}"
                        f"\n\tOld text: {dialogue.old_text}"
                        f"\n\tNew text: {dialogue.new_text}"
                    )
                    for dialogue in dialogues_changes
                ]
            )
            s_result = "\n".join(
                [
                    (
                        f"\n\tKey: {string.key}"
                        + (
                            f"\n\tSimilarity: {string.similarity:.2f}%"
                            if attr in show_similarity_in
                            else ""
                        )
                        + f"\n\tOld text: {string.old_text}"
                        f"\n\tNew text: {string.new_text}"
                    )
                    for string in strings_changes
                ]
            )

            text += f"\n{self._local_separator}\n{attr.capitalize()} dialogues changes: {d_result}"
            text += f"\n{self._local_separator}\n{attr.capitalize()} strings changes: {s_result}"

        return text

    def __call__(self, diff_results: list[DiffResult]) -> None:
        dial_diff, str_diff = diff_results
        filepath = dial_diff.filepath

        if filepath is None:
            return

        text = self.format_file_result(dial_diff, str_diff)

        result_file = Path(filepath).stem + ".log"
        log_filepath = self._output_dir / result_file

        self._file_writer(filepath=log_filepath, content=text)
        LOGGER.info(f"Saved results to {log_filepath}")
