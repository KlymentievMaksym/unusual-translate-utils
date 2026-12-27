from __future__ import annotations

import difflib
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from translate_utils.core.entities import OriginalDialogueLine
from translate_utils.core.interfaces import ReadStrategy, WriteStrategy
from translate_utils.infrastructure.parsing.renpy.original_parser import split_suffix_and_comment
from translate_utils.infrastructure.parsing.renpy.regexes import (
    DLG_ORIGINAL,
    DLG_TRANSLATED,
    RE_STRINGS_CONFIG,
    RE_TRANSLATE_CONFIG,
    STR_ORIGINAL,
)

_POS_COMMENT_RE = re.compile(
    r"^[ \t]*#[ \t]*(?:.*?[/\\])?(?P<script_position>[^/\\]+\.rpy:\d+)[ \t]*$"
)


@dataclass(slots=True)
class SyncStats:
    dialogues_matched: int = 0
    dialogues_unmatched: int = 0
    positions_updated: int = 0
    suffixes_added: int = 0
    conflicts: int = 0
    string_positions_updated: int = 0
    file_modified: bool = False


def _replace_line_number_in_position(script_position: str, new_line_number: int) -> str:
    prefix, sep, _ = script_position.rpartition(":")
    if not sep:
        return script_position
    return f"{prefix}:{new_line_number}"


class SyncService:
    def __init__(
        self,
        file_reader: ReadStrategy[str],
        file_writer: WriteStrategy[str],
        parse_original_dialogues: Callable[[str], list[OriginalDialogueLine]],
        parse_original_strings: Callable[[str], list[tuple[str, int]]] | None = None,
    ) -> None:
        self._file_reader = file_reader
        self._file_writer = file_writer
        self._parse_original_dialogues = parse_original_dialogues
        self._parse_original_strings = parse_original_strings

    def sync_file(
        self,
        translation_filepath: Path,
        original_filepath: Path,
        dry_run: bool = False,
    ) -> SyncStats:
        stats = SyncStats()
        if not translation_filepath.exists() or not original_filepath.exists():
            return stats

        tl_text = self._file_reader(translation_filepath)
        orig_text = self._file_reader(original_filepath)

        orig_dialogues = self._parse_original_dialogues(orig_text)
        updated_text = self._sync_dialogues(tl_text, orig_dialogues, stats)

        if self._parse_original_strings is not None:
            orig_strings = self._parse_original_strings(orig_text)
            updated_text = self._sync_string_positions(updated_text, orig_strings, stats)

        if updated_text != tl_text:
            stats.file_modified = True
            if not dry_run:
                self._file_writer(filepath=translation_filepath, content=updated_text)

        return stats

    def _sync_dialogues(
        self,
        tl_text: str,
        orig_dialogues: list[OriginalDialogueLine],
        stats: SyncStats,
    ) -> str:
        tl_matches = list(RE_TRANSLATE_CONFIG.pattern.finditer(tl_text))
        if not tl_matches or not orig_dialogues:
            stats.dialogues_unmatched += len(tl_matches)
            return tl_text

        tl_texts = [m.group(DLG_ORIGINAL) for m in tl_matches]
        orig_texts = [line.original_text for line in orig_dialogues]

        matcher = difflib.SequenceMatcher(None, tl_texts, orig_texts)
        replacements: list[tuple[int, int, str]] = []
        matched_tl_indices: set[int] = set()

        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag != "equal":
                continue

            for tl_idx, orig_idx in zip(range(i1, i2), range(j1, j2), strict=True):
                matched_tl_indices.add(tl_idx)
                stats.dialogues_matched += 1

                tl_match = tl_matches[tl_idx]
                orig_line = orig_dialogues[orig_idx]

                # 1. Update # path:line number
                old_pos = tl_match.group("script_position")
                new_pos = _replace_line_number_in_position(old_pos, orig_line.line_number)
                if old_pos != new_pos:
                    pos_start, pos_end = tl_match.span("script_position")
                    replacements.append((pos_start, pos_end, new_pos))
                    stats.positions_updated += 1

                # 2. Sync trailing suffix (with ..., nointeract, (what_args), ...)
                orig_suffix = orig_line.suffix.strip()
                if not orig_suffix:
                    continue

                closing_quote_end = tl_match.end(DLG_TRANSLATED) + 1
                line_end = tl_match.end()
                after_quote = tl_text[closing_quote_end:line_end]

                raw_suffix, raw_comment = split_suffix_and_comment(after_quote)
                tl_suffix = raw_suffix.strip()

                if not tl_suffix:
                    # Insert suffix right after the closing quote, preserving any trailing comment.
                    if raw_comment:
                        new_after = f" {orig_suffix} {raw_comment}"
                    else:
                        new_after = f" {orig_suffix}"
                    replacements.append((closing_quote_end, line_end, new_after))
                    stats.suffixes_added += 1
                elif tl_suffix != orig_suffix:
                    marker = f"ORIGINAL: {orig_suffix}"
                    if marker not in raw_comment:
                        conflict_note = f"# {marker}"
                        new_after = f"{after_quote.rstrip()} {conflict_note}"
                        replacements.append((closing_quote_end, line_end, new_after))
                        stats.conflicts += 1

        stats.dialogues_unmatched += len(tl_matches) - len(matched_tl_indices)

        if not replacements:
            return tl_text

        result = tl_text
        for start, end, replacement in sorted(replacements, key=lambda r: r[0], reverse=True):
            result = f"{result[:start]}{replacement}{result[end:]}"
        return result

    def _sync_string_positions(
        self,
        tl_text: str,
        orig_strings: list[tuple[str, int]],
        stats: SyncStats,
    ) -> str:
        if not orig_strings:
            return tl_text

        str_entries: list[tuple[str, int, int, str]] = []
        for match in RE_STRINGS_CONFIG.pattern.finditer(tl_text):
            m_start = match.start()
            if m_start == 0 or tl_text[m_start - 1] != "\n":
                continue
            prev_nl = tl_text.rfind("\n", 0, m_start - 1)
            prev_line_start = prev_nl + 1
            prev_line = tl_text[prev_line_start : m_start - 1]
            pos_match = _POS_COMMENT_RE.match(prev_line)
            if not pos_match:
                continue
            pos_start = prev_line_start + pos_match.start("script_position")
            pos_end = prev_line_start + pos_match.end("script_position")
            str_entries.append(
                (match.group(STR_ORIGINAL), pos_start, pos_end, pos_match.group("script_position"))
            )

        if not str_entries:
            return tl_text

        tl_texts = [e[0] for e in str_entries]
        orig_texts = [s[0] for s in orig_strings]
        matcher = difflib.SequenceMatcher(None, tl_texts, orig_texts)
        replacements: list[tuple[int, int, str]] = []

        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag != "equal":
                continue
            for tl_idx, orig_idx in zip(range(i1, i2), range(j1, j2), strict=True):
                _, pos_start, pos_end, old_pos = str_entries[tl_idx]
                _, new_line_num = orig_strings[orig_idx]
                new_pos = _replace_line_number_in_position(old_pos, new_line_num)
                if old_pos != new_pos:
                    replacements.append((pos_start, pos_end, new_pos))
                    stats.string_positions_updated += 1

        if not replacements:
            return tl_text

        result = tl_text
        for start, end, replacement in sorted(replacements, key=lambda r: r[0], reverse=True):
            result = f"{result[:start]}{replacement}{result[end:]}"
        return result
