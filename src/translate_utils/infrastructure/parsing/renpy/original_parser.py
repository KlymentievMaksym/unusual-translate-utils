from __future__ import annotations

import re

from translate_utils.core.entities import OriginalDialogueLine

_NON_DIALOGUE_KEYWORDS = frozenset(
    {
        "action",
        "assert",
        "break",
        "call",
        "camera",
        "class",
        "continue",
        "def",
        "default",
        "define",
        "elif",
        "else",
        "except",
        "finally",
        "for",
        "from",
        "hide",
        "if",
        "image",
        "import",
        "init",
        "jump",
        "label",
        "layeredimage",
        "menu",
        "new",
        "nvl",
        "old",
        "pass",
        "pause",
        "play",
        "python",
        "queue",
        "raise",
        "return",
        "scene",
        "screen",
        "show",
        "stop",
        "style",
        "text",
        "textbutton",
        "transform",
        "translate",
        "try",
        "voice",
        "while",
        "window",
        "with",
        "yield",
    }
)

_PREFIX_TOKEN_RE = re.compile(r"^[\w.@+-]+(?:\s+[\w.@+-]+)*$")
_MENU_CHOICE_RE = re.compile(r'^"(?P<text>(?:[^"\\]|\\.)*)"\s*:')
_GETTEXT_RE = re.compile(r'_\(\s*"(?P<text>(?:[^"\\]|\\.)*)"\s*\)')


def read_double_quoted_string(line: str, start_idx: int) -> tuple[str, int] | None:
    """Read a double-quoted string starting at start_idx, respecting backslash escapes."""
    if start_idx >= len(line) or line[start_idx] != '"':
        return None

    idx = start_idx + 1
    length = len(line)
    while idx < length:
        ch = line[idx]
        if ch == "\\":
            idx += 2
            continue
        if ch == '"':
            return line[start_idx + 1 : idx], idx + 1
        idx += 1

    return None


def split_suffix_and_comment(after_quote: str) -> tuple[str, str]:
    """Split text after a closing quote into (suffix_before_comment, inline_comment).

    Quote-aware so '#' inside arguments like (color="#ff0000") is NOT treated as a comment.
    """
    in_quote: str | None = None
    idx = 0
    length = len(after_quote)

    while idx < length:
        ch = after_quote[idx]
        if in_quote is not None:
            if ch == "\\":
                idx += 2
                continue
            if ch == in_quote:
                in_quote = None
        else:
            if ch in ('"', "'"):
                in_quote = ch
            elif ch == "#":
                return after_quote[:idx], after_quote[idx:]
        idx += 1

    return after_quote, ""


def _parse_single_dialogue_line(raw_line: str, line_number: int) -> OriginalDialogueLine | None:
    stripped = raw_line.lstrip()
    if not stripped or stripped.startswith(("#", "$")):
        return None

    character: str | None = None
    text_start: int

    if stripped.startswith('"'):
        first_quoted = read_double_quoted_string(stripped, 0)
        if first_quoted is None:
            return None
        first_text, after_first = first_quoted
        rest_after_first = stripped[after_first:]
        ws_len = len(rest_after_first) - len(rest_after_first.lstrip())
        after_ws = rest_after_first.lstrip()

        if after_ws.startswith('"') and ws_len > 0:
            # Dynamic quoted speaker: "Speaker" "Dialogue line"
            character = f'"{first_text}"'
            text_start = after_first + ws_len
        else:
            # Narrator line: "Dialogue line" ...
            raw_suffix, _ = split_suffix_and_comment(rest_after_first)
            suffix = raw_suffix.strip()
            if suffix.startswith(":"):
                # Menu choice line, not dialogue
                return None
            return OriginalDialogueLine(
                line_number=line_number,
                original_text=first_text,
                character=None,
                suffix=suffix,
            )
    else:
        quote_idx = stripped.find('"')
        if quote_idx == -1:
            return None
        prefix = stripped[:quote_idx]
        if not prefix or not prefix[-1].isspace():
            return None
        prefix_clean = prefix.strip()
        if not _PREFIX_TOKEN_RE.match(prefix_clean):
            return None
        first_token = prefix_clean.split()[0]
        if first_token in _NON_DIALOGUE_KEYWORDS:
            return None
        character = prefix_clean
        text_start = quote_idx

    parsed = read_double_quoted_string(stripped, text_start)
    if parsed is None:
        return None

    original_text, after_quote = parsed
    raw_suffix, _ = split_suffix_and_comment(stripped[after_quote:])
    suffix = raw_suffix.strip()
    if suffix.startswith(":"):
        return None

    return OriginalDialogueLine(
        line_number=line_number,
        original_text=original_text,
        character=character,
        suffix=suffix,
    )


def parse_original_dialogue_lines(file_text: str) -> list[OriginalDialogueLine]:
    """Parse dialogue lines (line numbers and trailing suffixes) from an original .rpy file."""
    lines: list[OriginalDialogueLine] = []
    for line_number, raw_line in enumerate(file_text.splitlines(), start=1):
        parsed = _parse_single_dialogue_line(raw_line, line_number)
        if parsed is not None:
            lines.append(parsed)
    return lines


def parse_original_string_positions(file_text: str) -> list[tuple[str, int]]:
    """Extract (text, 1-based line_number) for menu choices and _('...') strings in order."""
    entries: list[tuple[str, int]] = []
    for line_number, raw_line in enumerate(file_text.splitlines(), start=1):
        stripped = raw_line.lstrip()
        if not stripped or stripped.startswith("#"):
            continue
        menu_match = _MENU_CHOICE_RE.match(stripped)
        if menu_match:
            entries.append((menu_match.group("text"), line_number))
            continue
        for gettext_match in _GETTEXT_RE.finditer(stripped):
            entries.append((gettext_match.group("text"), line_number))
    return entries
