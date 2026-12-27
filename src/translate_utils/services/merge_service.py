from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from translate_utils.core.interfaces import ReadStrategy, WriteStrategy
from translate_utils.infrastructure.parsing.renpy.regexes import (
    DLG_HASH,
    DLG_LABEL,
    DLG_TRANSLATED,
    RE_STRINGS_CONFIG,
    RE_TRANSLATE_CONFIG,
    STR_INDENT,
    STR_ORIGINAL,
    STR_TRANSLATED,
)
from translate_utils.services.diff_service import ChangeEntry, ChangeSeverity, DiffResult

_TRANSLATE_LANG_RE = re.compile(r"^translate\s+(?P<lang>\w+)\s+(?!strings:)\w+:")
_STRINGS_HEADER_RE = re.compile(r"^translate\s+(?P<lang>\w+)\s+strings:[ \t]*$", re.MULTILINE)
_ANY_TRANSLATE_HEADER_RE = re.compile(r"^translate\s+\w+\s+", re.MULTILINE)
_POS_COMMENT_RE = re.compile(
    r"^[ \t]*#[ \t]*(?:.*?[/\\])?(?P<script_position>[^/\\]+\.rpy:\d+)[ \t]*$"
)


@dataclass(slots=True)
class MergeStats:
    dialogues_unchanged: int = 0
    dialogues_positions_updated: int = 0
    dialogues_headers_updated: int = 0
    dialogues_changed: int = 0
    dialogues_added: int = 0
    dialogues_removed: int = 0
    strings_unchanged: int = 0
    strings_positions_updated: int = 0
    strings_changed: int = 0
    strings_added: int = 0
    strings_removed: int = 0
    strings_skipped_duplicates: int = 0
    added_string_keys: list[str] = field(default_factory=list)
    file_modified: bool = False

    @property
    def total_changes(self) -> int:
        return (
            self.dialogues_positions_updated
            + self.dialogues_headers_updated
            + self.dialogues_changed
            + self.dialogues_added
            + self.dialogues_removed
            + self.strings_positions_updated
            + self.strings_changed
            + self.strings_added
            + self.strings_removed
        )


@dataclass(frozen=True, slots=True)
class _DialogueBlock:
    key: str
    raw: str
    start: int
    end: int
    leading_trivia: str
    match: re.Match[str]


@dataclass(frozen=True, slots=True)
class _StringBlock:
    key: str
    raw: str
    indent: str
    start: int
    end: int
    leading_trivia: str
    pos_line_len: int = 0
    script_position: str | None = None


def _is_translated(old_text: str | None, old_translation: str | None) -> bool:
    if not old_translation:
        return False
    return old_translation != old_text


def _extract_leading_trivia(gap: str) -> str:
    """Keep trivia lines and preserve whether a blank line separated them from the block."""
    if not gap.strip():
        return ""
    # Trim leading blank lines while keeping trailing blank-line separation intact.
    stripped_start = gap.lstrip("\r\n")
    has_trailing_blank = stripped_start.endswith("\n\n") or stripped_start.endswith("\r\n\r\n")
    core = stripped_start.strip("\r\n")
    return f"{core}\n\n" if has_trailing_blank else f"{core}\n"


def _with_leading_trivia(trivia: str, body: str) -> str:
    return f"{trivia}{body}" if trivia else body


def _comment_out_lines(text: str, indent: str = "") -> str:
    result: list[str] = []
    for line in text.split("\n"):
        if line.strip():
            if indent and line.startswith(indent):
                result.append(f"{indent}# {line[len(indent) :]}")
            elif indent:
                result.append(f"{indent}# {line.lstrip()}")
            else:
                result.append(f"# {line}")
        else:
            result.append(f"{indent}#")
    return "\n".join(result)


def _format_removed_block(block_text: str, indent: str = "") -> str:
    return f"{indent}# REMOVED:\n{_comment_out_lines(block_text, indent=indent)}"


def _format_added_block(block_text: str, indent: str = "") -> str:
    return f"{indent}# ADDED:\n{block_text}"


def _replace_match_span(text: str, start: int, end: int, replacement: str) -> str:
    return f"{text[:start]}{replacement}{text[end:]}"


def _detect_lang(file_text: str) -> str | None:
    for line in file_text.splitlines():
        m = _TRANSLATE_LANG_RE.match(line)
        if m:
            return m.group("lang")
    m = _STRINGS_HEADER_RE.search(file_text)
    if m:
        return m.group("lang")
    return None


def _replace_translate_lang(block_raw: str, target_lang: str | None) -> str:
    if not target_lang:
        return block_raw
    return re.sub(
        r"^(translate\s+)(\w+)(\s+)",
        rf"\g<1>{target_lang}\g<3>",
        block_raw,
        count=1,
        flags=re.MULTILINE,
    )


def _update_dialogue_block_meta(
    block: _DialogueBlock,
    new_script_position: str | None,
    new_key: str,
) -> tuple[str, bool, bool]:
    raw = block.raw
    match = block.match

    replacements: list[tuple[int, int, str]] = []
    pos_updated = False
    header_updated = False

    if new_script_position:
        pos_start, pos_end = match.span("script_position")
        old_pos = match.group("script_position")
        if old_pos != new_script_position:
            replacements.append(
                (pos_start - block.start, pos_end - block.start, new_script_position)
            )
            pos_updated = True

    old_key = f"{match.group(DLG_LABEL)}_{match.group(DLG_HASH)}"
    if new_key and old_key != new_key:
        label_start = match.start(DLG_LABEL) - block.start
        hash_end = match.end(DLG_HASH) - block.start
        replacements.append((label_start, hash_end, new_key))
        header_updated = True

    for start, end, replacement in sorted(replacements, key=lambda r: r[0], reverse=True):
        raw = _replace_match_span(raw, start, end, replacement)

    return raw, pos_updated, header_updated


def _parse_dialogue_blocks(text: str) -> tuple[list[_DialogueBlock], int, int]:
    matches = list(RE_TRANSLATE_CONFIG.pattern.finditer(text))
    if not matches:
        return [], 0, 0

    blocks: list[_DialogueBlock] = []
    first_raw = matches[0].group(0)
    first_start = matches[0].start() + (len(first_raw) - len(first_raw.lstrip("\r\n")))
    last_end = matches[-1].end()

    prev_end = 0
    for idx, match in enumerate(matches):
        full_raw = match.group(0)
        leading_nl = len(full_raw) - len(full_raw.lstrip("\r\n"))
        b_start = match.start() + leading_nl
        b_raw = full_raw[leading_nl:]

        data = match.groupdict()
        key = f"{data[DLG_LABEL]}_{data[DLG_HASH]}"
        leading = ""
        if idx > 0:
            gap = text[prev_end:b_start]
            leading = _extract_leading_trivia(gap)

        blocks.append(
            _DialogueBlock(
                key=key,
                raw=b_raw,
                start=b_start,
                end=match.end(),
                leading_trivia=leading,
                match=match,
            )
        )
        prev_end = match.end()

    return blocks, first_start, last_end


def _find_strings_sections(text: str) -> list[tuple[int, int, str]]:
    sections: list[tuple[int, int, str]] = []
    for header in _STRINGS_HEADER_RE.finditer(text):
        start = header.start()
        next_header = _ANY_TRANSLATE_HEADER_RE.search(text, header.end())
        end = next_header.start() if next_header else len(text)
        sections.append((start, end, header.group("lang")))
    return sections


def _parse_string_blocks(
    section_text: str, body_offset: int
) -> tuple[list[_StringBlock], str, str]:
    body = section_text[body_offset:]
    matches = list(RE_STRINGS_CONFIG.pattern.finditer(body))
    if not matches:
        return [], _extract_leading_trivia(body).rstrip("\n"), ""

    blocks: list[_StringBlock] = []
    spans: list[tuple[int, int, int, str | None]] = []

    for match in matches:
        m_start = match.start()
        m_end = match.end()
        pos_line_len = 0
        script_pos: str | None = None

        if m_start > 0 and body[m_start - 1] == "\n":
            prev_nl = body.rfind("\n", 0, m_start - 1)
            prev_line_start = prev_nl + 1
            prev_line = body[prev_line_start : m_start - 1]
            pos_match = _POS_COMMENT_RE.match(prev_line)
            if pos_match:
                pos_line_len = m_start - prev_line_start
                m_start = prev_line_start
                script_pos = pos_match.group("script_position")

        spans.append((m_start, m_end, pos_line_len, script_pos))

    prefix_trivia = _extract_leading_trivia(body[: spans[0][0]]).rstrip("\n")
    suffix_trivia = _extract_leading_trivia(body[spans[-1][1] :]).rstrip("\n")

    for idx, (match, (b_start, b_end, pos_line_len, script_pos)) in enumerate(
        zip(matches, spans, strict=True)
    ):
        leading = ""
        if idx > 0:
            gap = body[spans[idx - 1][1] : b_start]
            leading = _extract_leading_trivia(gap)

        blocks.append(
            _StringBlock(
                key=match.group(STR_ORIGINAL),
                raw=body[b_start:b_end],
                indent=match.group(STR_INDENT),
                start=b_start,
                end=b_end,
                leading_trivia=leading,
                pos_line_len=pos_line_len,
                script_position=script_pos,
            )
        )

    return blocks, prefix_trivia, suffix_trivia


def _update_string_position(
    old_block: _StringBlock, new_block: _StringBlock | None
) -> tuple[str, bool]:
    if new_block is None or new_block.pos_line_len == 0 or new_block.script_position is None:
        return old_block.raw, False

    new_pos_line = new_block.raw[: new_block.pos_line_len]
    if old_block.pos_line_len > 0:
        if old_block.script_position == new_block.script_position:
            return old_block.raw, False
        old_pos_line = old_block.raw[: old_block.pos_line_len]
        old_pos_match = re.search(r"[^/\\]+\.rpy:\d+", old_pos_line)
        if old_pos_match:
            updated_pos_line = _replace_match_span(
                old_pos_line,
                old_pos_match.start(),
                old_pos_match.end(),
                new_block.script_position,
            )
            return updated_pos_line + old_block.raw[old_block.pos_line_len :], True
        return new_pos_line + old_block.raw[old_block.pos_line_len :], True

    return new_pos_line + old_block.raw, True


class MergeService:
    def __init__(self, file_reader: ReadStrategy[str], file_writer: WriteStrategy[str]) -> None:
        self._file_reader = file_reader
        self._file_writer = file_writer

    def update_file_from_source(
        self,
        target_filepath: Path,
        source_filepath: Path,
        dial_diff: DiffResult,
        str_diff: DiffResult,
        existing_other_dir1_strings: set[str] | None = None,
        dry_run: bool = False,
        sort_strings: bool = False,
    ) -> MergeStats:
        stats = MergeStats()
        if not target_filepath.exists() or not source_filepath.exists():
            return stats

        target_text = self._file_reader(target_filepath)
        source_text = self._file_reader(source_filepath)
        target_lang = _detect_lang(target_text) or _detect_lang(source_text)

        updated_text = self._merge_dialogues(
            target_text, source_text, dial_diff, target_lang, stats
        )
        updated_text = self._merge_strings(
            updated_text,
            source_text,
            str_diff,
            target_lang,
            existing_other_dir1_strings or set(),
            stats,
            sort_strings=sort_strings,
        )

        if updated_text != target_text:
            stats.file_modified = True
            if not dry_run:
                self._file_writer(filepath=target_filepath, content=updated_text)

        return stats

    def _merge_dialogues(
        self,
        target_text: str,
        source_text: str,
        dial_diff: DiffResult,
        target_lang: str | None,
        stats: MergeStats,
    ) -> str:
        # Exclude strings sections when scanning dialogue blocks so ordering stays clean.
        target_sections = _find_strings_sections(target_text)
        source_sections = _find_strings_sections(source_text)

        target_dial_end_limit = target_sections[0][0] if target_sections else len(target_text)
        source_dial_end_limit = source_sections[0][0] if source_sections else len(source_text)

        target_prefix_region = target_text[:target_dial_end_limit]
        target_tail_region = target_text[target_dial_end_limit:]
        source_prefix_region = source_text[:source_dial_end_limit]

        old_blocks, old_first_start, old_last_end = _parse_dialogue_blocks(target_prefix_region)
        new_blocks, _, _ = _parse_dialogue_blocks(source_prefix_region)

        if not old_blocks and not new_blocks:
            return target_text

        old_by_key = {b.key: b for b in old_blocks}

        unchanged_by_new: dict[str, ChangeEntry] = {}
        changed_by_new: dict[str, ChangeEntry] = {}
        added_by_new: dict[str, ChangeEntry] = {}
        removed_old_keys: set[str] = set()
        old_to_new_key: dict[str, str] = {}

        for entry in dial_diff.entries:
            if entry.severity is ChangeSeverity.UNCHANGED:
                unchanged_by_new[entry.key] = entry
                if entry.old_key:
                    old_to_new_key[entry.old_key] = entry.key
            elif entry.severity in (ChangeSeverity.MINOR, ChangeSeverity.MAJOR):
                changed_by_new[entry.key] = entry
                if entry.old_key:
                    old_to_new_key[entry.old_key] = entry.key
            elif entry.severity is ChangeSeverity.ADDED:
                added_by_new[entry.key] = entry
            elif entry.severity is ChangeSeverity.REMOVED:
                removed_old_keys.add(entry.old_key or entry.key)

        # Anchor each REMOVED block right after the nearest preceding kept block in dir1.
        removed_at_start: list[_DialogueBlock] = []
        removed_after: defaultdict[str, list[_DialogueBlock]] = defaultdict(list)
        last_kept_new_key: str | None = None

        for old_block in old_blocks:
            if old_block.key in removed_old_keys:
                if last_kept_new_key is None:
                    removed_at_start.append(old_block)
                else:
                    removed_after[last_kept_new_key].append(old_block)
            elif old_block.key in old_to_new_key:
                last_kept_new_key = old_to_new_key[old_block.key]

        # If a removed block was anchored to a key not present in source_blocks, keep it at end.
        new_keys_set = {b.key for b in new_blocks}
        orphaned_removed: list[_DialogueBlock] = []
        for anchor_key in list(removed_after):
            if anchor_key not in new_keys_set:
                orphaned_removed.extend(removed_after.pop(anchor_key))

        emitted_chunks: list[str] = []

        def _emit_removed(block: _DialogueBlock) -> None:
            emitted_chunks.append(
                _with_leading_trivia(block.leading_trivia, _format_removed_block(block.raw))
            )
            stats.dialogues_removed += 1

        for rem_block in removed_at_start:
            _emit_removed(rem_block)

        emitted_old_keys: set[str] = set()

        for new_block in new_blocks:
            if new_block.key in unchanged_by_new:
                entry = unchanged_by_new[new_block.key]
                old_key = entry.old_key or entry.key
                matched_old = old_by_key.get(old_key)
                if matched_old is not None:
                    emitted_old_keys.add(old_key)
                    updated_raw, pos_upd, hdr_upd = _update_dialogue_block_meta(
                        matched_old,
                        entry.new_script_position,
                        new_block.key,
                    )
                    if pos_upd:
                        stats.dialogues_positions_updated += 1
                    if hdr_upd:
                        stats.dialogues_headers_updated += 1
                    stats.dialogues_unchanged += 1
                    emitted_chunks.append(
                        _with_leading_trivia(matched_old.leading_trivia, updated_raw)
                    )
                else:
                    emitted_chunks.append(
                        _format_added_block(_replace_translate_lang(new_block.raw, target_lang))
                    )
                    stats.dialogues_added += 1

            elif new_block.key in changed_by_new:
                entry = changed_by_new[new_block.key]
                changed_old_key = entry.old_key
                matched_old = old_by_key.get(changed_old_key) if changed_old_key else None
                if matched_old is not None and changed_old_key is not None:
                    emitted_old_keys.add(changed_old_key)

                body_parts: list[str] = []
                if _is_translated(entry.old_text, entry.old_translation):
                    body_parts.append(
                        f"# CHANGED: {changed_old_key} -> {entry.key}. "
                        f'"{entry.old_text}", "{entry.old_translation}"'
                    )
                body_parts.append(_replace_translate_lang(new_block.raw, target_lang))
                leading = matched_old.leading_trivia if matched_old is not None else ""
                emitted_chunks.append(_with_leading_trivia(leading, "\n".join(body_parts)))
                stats.dialogues_changed += 1

            else:
                # ADDED block (or unmatched source block)
                emitted_chunks.append(
                    _format_added_block(_replace_translate_lang(new_block.raw, target_lang))
                )
                stats.dialogues_added += 1

            for rem_block in removed_after.get(new_block.key, []):
                _emit_removed(rem_block)

        for rem_block in orphaned_removed:
            _emit_removed(rem_block)

        # Preserve any raw old dialogue blocks not accounted for by diff (safety net).
        for old_block in old_blocks:
            if old_block.key not in emitted_old_keys and old_block.key not in removed_old_keys:
                emitted_chunks.append(_with_leading_trivia(old_block.leading_trivia, old_block.raw))

        if old_blocks:
            header_prefix = target_prefix_region[:old_first_start]
            trailing_after = target_prefix_region[old_last_end:]
            merged_dialogues = "\n\n".join(emitted_chunks)
            new_prefix_region = f"{header_prefix}{merged_dialogues}{trailing_after}"
        else:
            merged_dialogues = "\n\n".join(emitted_chunks)
            if not target_prefix_region or target_prefix_region.endswith("\n\n"):
                sep = ""
            elif target_prefix_region.endswith("\n"):
                sep = "\n"
            else:
                sep = "\n\n"
            tail_sep = (
                "\n\n" if target_tail_region and not target_tail_region.startswith("\n") else ""
            )
            new_prefix_region = f"{target_prefix_region}{sep}{merged_dialogues}{tail_sep}"

        return f"{new_prefix_region}{target_tail_region}"

    def _merge_strings(
        self,
        target_text: str,
        source_text: str,
        str_diff: DiffResult,
        target_lang: str | None,
        existing_other_dir1_strings: set[str],
        stats: MergeStats,
        sort_strings: bool = False,
    ) -> str:
        target_sections = _find_strings_sections(target_text)
        source_sections = _find_strings_sections(source_text)

        if not target_sections and not source_sections:
            return target_text

        # Parse all source string blocks in order.
        new_blocks: list[_StringBlock] = []
        for s_start, s_end, _ in source_sections:
            section_text = source_text[s_start:s_end]
            header_end = section_text.find("\n")
            body_offset = header_end + 1 if header_end != -1 else len(section_text)
            blocks, _, _ = _parse_string_blocks(section_text, body_offset)
            new_blocks.extend(blocks)

        unchanged_by_new: dict[str, ChangeEntry] = {}
        changed_by_new: dict[str, ChangeEntry] = {}
        unchanged_by_old: dict[str, ChangeEntry] = {}
        changed_by_old: dict[str, ChangeEntry] = {}
        added_by_new: dict[str, ChangeEntry] = {}
        removed_old_keys: set[str] = set()
        old_to_new_key: dict[str, str] = {}

        for entry in str_diff.entries:
            if entry.severity is ChangeSeverity.UNCHANGED:
                unchanged_by_new[entry.key] = entry
                if entry.old_text:
                    unchanged_by_old[entry.old_text] = entry
                    old_to_new_key[entry.old_text] = entry.key
            elif entry.severity in (ChangeSeverity.MINOR, ChangeSeverity.MAJOR):
                changed_by_new[entry.key] = entry
                if entry.old_text:
                    changed_by_old[entry.old_text] = entry
                    old_to_new_key[entry.old_text] = entry.key
            elif entry.severity is ChangeSeverity.ADDED:
                added_by_new[entry.key] = entry
            elif entry.severity is ChangeSeverity.REMOVED:
                removed_old_keys.add(entry.old_text or entry.key)

        if not target_sections:
            # Target file has no strings section yet — append non-duplicate added strings.
            added_chunks: list[str] = []
            for new_block in new_blocks:
                if new_block.key not in added_by_new:
                    continue
                if new_block.key in existing_other_dir1_strings:
                    stats.strings_skipped_duplicates += 1
                    continue
                added_chunks.append(_format_added_block(new_block.raw, indent=new_block.indent))
                stats.strings_added += 1
                stats.added_string_keys.append(new_block.key)

            if not added_chunks:
                return target_text

            lang = target_lang or "ukrainian"
            if not target_text or target_text.endswith("\n\n"):
                sep = ""
            elif target_text.endswith("\n"):
                sep = "\n"
            else:
                sep = "\n\n"
            return (
                f"{target_text}{sep}translate {lang} strings:\n\n"
                + "\n\n".join(added_chunks)
                + "\n"
            )

        # Collect all target string blocks across sections.
        old_blocks: list[_StringBlock] = []
        first_prefix_trivia = ""
        last_suffix_trivia = ""

        for idx, (t_start, t_end, _) in enumerate(target_sections):
            section_text = target_text[t_start:t_end]
            header_end = section_text.find("\n")
            body_offset = header_end + 1 if header_end != -1 else len(section_text)
            blocks, prefix_trivia, suffix_trivia = _parse_string_blocks(section_text, body_offset)
            if idx == 0:
                first_prefix_trivia = prefix_trivia
            last_suffix_trivia = suffix_trivia
            old_blocks.extend(blocks)

        old_by_key = {b.key: b for b in old_blocks}
        new_by_key = {b.key: b for b in new_blocks}

        emitted_chunks: list[str] = []
        if first_prefix_trivia:
            emitted_chunks.append(first_prefix_trivia)

        def _emit_removed_str(block: _StringBlock) -> None:
            emitted_chunks.append(
                _with_leading_trivia(
                    block.leading_trivia, _format_removed_block(block.raw, indent=block.indent)
                )
            )
            stats.strings_removed += 1

        if sort_strings:
            removed_at_start: list[_StringBlock] = []
            removed_after: defaultdict[str, list[_StringBlock]] = defaultdict(list)
            last_kept_new_key: str | None = None

            for old_block in old_blocks:
                if old_block.key in removed_old_keys:
                    if last_kept_new_key is None:
                        removed_at_start.append(old_block)
                    else:
                        removed_after[last_kept_new_key].append(old_block)
                elif old_block.key in old_to_new_key:
                    last_kept_new_key = old_to_new_key[old_block.key]

            new_keys_set = {b.key for b in new_blocks}
            orphaned_removed: list[_StringBlock] = []
            for anchor_key in list(removed_after):
                if anchor_key not in new_keys_set:
                    orphaned_removed.extend(removed_after.pop(anchor_key))

            for rem_block in removed_at_start:
                _emit_removed_str(rem_block)

            emitted_old_keys: set[str] = set()

            for new_block in new_blocks:
                if new_block.key in unchanged_by_new:
                    entry = unchanged_by_new[new_block.key]
                    old_key = entry.old_text or entry.key
                    matched_old = old_by_key.get(old_key)
                    if matched_old is not None:
                        emitted_old_keys.add(old_key)
                        updated_raw, pos_upd = _update_string_position(
                            matched_old, new_by_key.get(new_block.key)
                        )
                        if pos_upd:
                            stats.strings_positions_updated += 1
                        stats.strings_unchanged += 1
                        emitted_chunks.append(
                            _with_leading_trivia(matched_old.leading_trivia, updated_raw)
                        )
                    else:
                        if new_block.key in existing_other_dir1_strings:
                            stats.strings_skipped_duplicates += 1
                        else:
                            emitted_chunks.append(
                                _format_added_block(new_block.raw, indent=new_block.indent)
                            )
                            stats.strings_added += 1
                            stats.added_string_keys.append(new_block.key)

                elif new_block.key in changed_by_new:
                    entry = changed_by_new[new_block.key]
                    changed_old_key = entry.old_text
                    matched_old = old_by_key.get(changed_old_key) if changed_old_key else None
                    if matched_old is not None and changed_old_key is not None:
                        emitted_old_keys.add(changed_old_key)

                    indent = matched_old.indent if matched_old is not None else new_block.indent
                    body_parts: list[str] = []
                    if _is_translated(entry.old_text, entry.old_translation):
                        body_parts.append(
                            f'{indent}# CHANGED: "{entry.old_text}", "{entry.old_translation}"'
                        )
                    body_parts.append(new_block.raw)
                    leading = matched_old.leading_trivia if matched_old is not None else ""
                    emitted_chunks.append(_with_leading_trivia(leading, "\n".join(body_parts)))
                    stats.strings_changed += 1

                elif new_block.key in added_by_new:
                    if new_block.key in existing_other_dir1_strings:
                        stats.strings_skipped_duplicates += 1
                    else:
                        emitted_chunks.append(
                            _format_added_block(new_block.raw, indent=new_block.indent)
                        )
                        stats.strings_added += 1
                        stats.added_string_keys.append(new_block.key)

                for rem_block in removed_after.get(new_block.key, []):
                    _emit_removed_str(rem_block)

            for rem_block in orphaned_removed:
                _emit_removed_str(rem_block)

            # Preserve any raw target string blocks filtered out before diff (e.g. cleaned dupes).
            for old_block in old_blocks:
                if old_block.key not in emitted_old_keys and old_block.key not in removed_old_keys:
                    emitted_chunks.append(
                        _with_leading_trivia(old_block.leading_trivia, old_block.raw)
                    )
        else:
            # Keep existing dir1 string order and append new ADDED strings at the end.
            for old_block in old_blocks:
                if old_block.key in removed_old_keys:
                    _emit_removed_str(old_block)
                elif old_block.key in unchanged_by_old:
                    entry = unchanged_by_old[old_block.key]
                    updated_raw, pos_upd = _update_string_position(
                        old_block, new_by_key.get(entry.key)
                    )
                    if pos_upd:
                        stats.strings_positions_updated += 1
                    stats.strings_unchanged += 1
                    emitted_chunks.append(
                        _with_leading_trivia(old_block.leading_trivia, updated_raw)
                    )
                elif old_block.key in changed_by_old:
                    entry = changed_by_old[old_block.key]
                    matched_new = new_by_key.get(entry.key)
                    if matched_new is None:
                        emitted_chunks.append(
                            _with_leading_trivia(old_block.leading_trivia, old_block.raw)
                        )
                        continue
                    body_parts = []
                    if _is_translated(entry.old_text, entry.old_translation):
                        body_parts.append(
                            f"{old_block.indent}# CHANGED: "
                            f'"{entry.old_text}", "{entry.old_translation}"'
                        )
                    body_parts.append(matched_new.raw)
                    emitted_chunks.append(
                        _with_leading_trivia(old_block.leading_trivia, "\n".join(body_parts))
                    )
                    stats.strings_changed += 1
                else:
                    emitted_chunks.append(
                        _with_leading_trivia(old_block.leading_trivia, old_block.raw)
                    )

            for new_block in new_blocks:
                if new_block.key in added_by_new:
                    if new_block.key in existing_other_dir1_strings:
                        stats.strings_skipped_duplicates += 1
                    else:
                        emitted_chunks.append(
                            _format_added_block(new_block.raw, indent=new_block.indent)
                        )
                        stats.strings_added += 1
                        stats.added_string_keys.append(new_block.key)

        if last_suffix_trivia:
            emitted_chunks.append(last_suffix_trivia)

        first_start, first_end, first_lang = target_sections[0]
        first_header = f"translate {first_lang} strings:"
        merged_body = "\n\n".join(emitted_chunks)
        new_first_section = (
            f"{first_header}\n\n{merged_body}\n" if merged_body else f"{first_header}\n"
        )

        # If there were extra strings sections, remove them from the back first.
        result = target_text
        for t_start, t_end, _ in reversed(target_sections[1:]):
            result = result[:t_start] + result[t_end:]

        return result[:first_start] + new_first_section + result[first_end:]

    def apply_unchanged_translations(
        self, target_filepath: Path, dial_diff: DiffResult, str_diff: DiffResult
    ) -> int:
        if not target_filepath.exists():
            return 0

        file_text = self._file_reader(target_filepath)
        applied_count = 0

        dial_entries = [
            e
            for e in dial_diff.entries
            if e.severity == ChangeSeverity.UNCHANGED and e.old_translation
        ]

        if dial_entries:
            dial_lookup = {e.key: e.old_translation for e in dial_entries}

            def replace_dialogue(match: re.Match[str]) -> str:
                nonlocal applied_count
                data = match.groupdict()
                key = f"{data[DLG_LABEL]}_{data[DLG_HASH]}"

                if key in dial_lookup:
                    old_translation = dial_lookup[key]
                    applied_count += 1

                    start, end = match.span(DLG_TRANSLATED)
                    match_start = match.start()
                    full_match = match.group(0)

                    prefix = full_match[: start - match_start]
                    suffix = full_match[end - match_start :]
                    return f"{prefix}{old_translation}{suffix}"

                return match.group(0)

            file_text = RE_TRANSLATE_CONFIG.pattern.sub(replace_dialogue, file_text)

        str_entries = [
            e
            for e in str_diff.entries
            if e.severity == ChangeSeverity.UNCHANGED and e.old_translation
        ]

        if str_entries:
            str_lookup = {e.key: e.old_translation for e in str_entries}

            def replace_string(match: re.Match[str]) -> str:
                nonlocal applied_count
                data = match.groupdict()
                key = data.get(STR_ORIGINAL)

                if key in str_lookup:
                    old_translation = str_lookup[key]
                    old_translation = old_translation if old_translation is not None else ""
                    applied_count += 1

                    start, end = match.span(STR_TRANSLATED)
                    match_start = match.start()
                    full_match = match.group(0)

                    return (
                        full_match[: start - match_start]
                        + old_translation
                        + full_match[end - match_start :]
                    )

                return match.group(0)

            file_text = RE_STRINGS_CONFIG.pattern.sub(replace_string, file_text)

        if applied_count > 0:
            self._file_writer(filepath=target_filepath, content=file_text)

        return applied_count
