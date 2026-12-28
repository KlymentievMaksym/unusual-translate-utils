from pathlib import Path

from translate_utils.infrastructure.parsing.renpy.parser import (
    RegexDialAndStrParser,
    RegexDialogueParser,
    RegexStringParser,
)
from translate_utils.infrastructure.parsing.renpy.regexes import (
    RE_STRINGS_CONFIG,
    RE_TRANSLATE_CONFIG,
)
from translate_utils.services.diff_service import DialogueSequenceDiff, StringDiff
from translate_utils.services.merge_service import MergeService, MergeStats


def _make_parser() -> RegexDialAndStrParser:
    return RegexDialAndStrParser(
        dialogue_parser=RegexDialogueParser(RE_TRANSLATE_CONFIG),
        string_parser=RegexStringParser(RE_STRINGS_CONFIG),
    )


def _run_merge(
    tmp_path: Path,
    dir1_content: str,
    dir2_content: str,
    existing_other_strings: set[str] | None = None,
    dry_run: bool = False,
    sort_strings: bool = False,
) -> tuple[str, MergeStats]:
    dir1_file = tmp_path / "dir1" / "akane_events.rpy"
    dir2_file = tmp_path / "dir2" / "akane_events.rpy"
    dir1_file.parent.mkdir(parents=True, exist_ok=True)
    dir2_file.parent.mkdir(parents=True, exist_ok=True)
    dir1_file.write_text(dir1_content, encoding="utf-8-sig")
    dir2_file.write_text(dir2_content, encoding="utf-8-sig")

    parser = _make_parser()
    parsed1 = parser(dir1_content)
    parsed2 = parser(dir2_content)

    dial_diff = DialogueSequenceDiff().compare(
        list(parsed1.dialogues.values()), list(parsed2.dialogues.values())
    )
    str_diff = StringDiff().compare(parsed1.strings, parsed2.strings)

    def _writer(filepath: str | Path, content: str) -> None:
        Path(filepath).write_text(content, encoding="utf-8-sig")

    service = MergeService(
        file_reader=lambda p: Path(p).read_text(encoding="utf-8-sig"),
        file_writer=_writer,
    )
    stats = service.update_file_from_source(
        target_filepath=dir1_file,
        source_filepath=dir2_file,
        dial_diff=dial_diff,
        str_diff=str_diff,
        existing_other_dir1_strings=existing_other_strings,
        dry_run=dry_run,
        sort_strings=sort_strings,
    )
    return dir1_file.read_text(encoding="utf-8-sig"), stats


def test_merge_updates_dir1_dialogues_in_dir2_order(tmp_path: Path) -> None:
    dir1 = """# Header comment

# game/game/akane_events.rpy:10
translate ukrainian label_1111:

    # a "Hello world"
    a "Привіт світе" with dissolve

# game/game/akane_events.rpy:15
translate ukrainian label_2222:

    # a "Old removed line"
    a "Старий рядок"

# game/game/akane_events.rpy:20
translate ukrainian label_3333:

    # a "How are you today?"
    a "Як твої справи сьогодні?"

# game/game/akane_events.rpy:25
translate ukrainian label_4444:

    # a "Untranslated line!"
    a "Untranslated line!"
"""
    dir2 = """# game/game/akane_events.rpy:12
translate russian label_1111_new:

    # a "Hello world"
    a "Hello world"

# game/game/akane_events.rpy:18
translate russian label_5555:

    # a "Brand new line"
    a "Brand new line"

# game/game/akane_events.rpy:22
translate russian label_3333_new:

    # a "How are you doing today?"
    a "How are you doing today?"

# game/game/akane_events.rpy:28
translate russian label_4444_new:

    # a "Untranslated line?"
    a "Untranslated line?"
"""
    merged, stats = _run_merge(tmp_path, dir1, dir2)

    assert stats.file_modified is True
    assert stats.dialogues_unchanged == 1
    assert stats.dialogues_positions_updated == 1
    assert stats.dialogues_headers_updated == 1
    assert stats.dialogues_changed == 2
    assert stats.dialogues_added == 1
    assert stats.dialogues_removed == 1

    # Header and prefix preserved, position and label_hash updated, <lang> kept as ukrainian
    assert "# Header comment" in merged
    assert "# game/game/akane_events.rpy:12" in merged
    assert "translate ukrainian label_1111_new:" in merged
    assert 'a "Привіт світе" with dissolve' in merged
    assert "translate russian" not in merged

    # Removed block is commented out with header
    assert (
        "# REMOVED:\n# # game/game/akane_events.rpy:15\n# translate ukrainian label_2222:" in merged
    )

    # Added block gets # ADDED: header
    assert "# ADDED:\n# game/game/akane_events.rpy:18\ntranslate ukrainian label_5555:" in merged

    # Translated changed line gets # CHANGED comment with old keys and texts
    assert (
        '# CHANGED: label_3333 -> label_3333_new. "How are you today?", "Як твої справи сьогодні?"'
        in merged
    )
    assert '# a "How are you doing today?"' in merged

    # Untranslated changed line is replaced silently without # CHANGED
    assert "label_4444 ->" not in merged
    assert '# a "Untranslated line?"' in merged

    # Ordering matches dir2: label_1111_new < label_5555 < label_3333_new < label_4444_new
    assert (
        merged.index("label_1111_new:")
        < merged.index("label_5555:")
        < merged.index("label_3333_new:")
        < merged.index("label_4444_new:")
    )

    # Idempotency: re-running merge makes no further changes
    merged_again, stats_again = _run_merge(tmp_path, merged, dir2)
    assert merged_again == merged
    assert stats_again.file_modified is False


def test_merge_strings_skips_duplicates_and_comments_removed(tmp_path: Path) -> None:
    dir1 = """translate ukrainian strings:

    # game/game/ui.rpy:10
    old "Yes"
    new "Так"

    # game/game/ui.rpy:15
    old "Old option"
    new "Стара опція"

    # game/game/ui.rpy:20
    old "Save game now"
    new "Зберегти гру зараз"

    # game/game/ui.rpy:25
    old "Untranslated button"
    new "Untranslated button"
"""
    dir2 = """translate ukrainian strings:

    # game/game/ui.rpy:11
    old "Yes"
    new "Yes"

    # game/game/ui.rpy:21
    old "Save the game now"
    new "Save the game now"

    # game/game/ui.rpy:26
    old "Untranslated button!"
    new "Untranslated button!"

    # game/game/ui.rpy:30
    old "Already elsewhere"
    new "Already elsewhere"

    # game/game/ui.rpy:35
    old "Brand new button"
    new "Brand new button"
"""
    merged, stats = _run_merge(
        tmp_path,
        dir1,
        dir2,
        existing_other_strings={"Already elsewhere"},
    )

    assert stats.file_modified is True
    assert stats.strings_positions_updated == 1
    assert stats.strings_removed == 1
    assert stats.strings_changed == 2
    assert stats.strings_added == 1
    assert stats.strings_skipped_duplicates == 1

    # Unchanged string keeps translation and updates line number
    assert '# game/game/ui.rpy:11\n    old "Yes"\n    new "Так"' in merged

    # Removed string is commented with # REMOVED:
    assert (
        "    # REMOVED:\n"
        "    # # game/game/ui.rpy:15\n"
        '    # old "Old option"\n'
        '    # new "Стара опція"'
    ) in merged

    # Changed translated string gets # CHANGED comment without label_hash
    assert '    # CHANGED: "Save game now", "Зберегти гру зараз"' in merged
    assert 'old "Save the game now"' in merged

    # Untranslated changed string replaced silently
    assert 'CHANGED: "Untranslated button"' not in merged
    assert 'old "Untranslated button!"' in merged

    # Duplicate from another dir1 file is NOT added
    assert '"Already elsewhere"' not in merged

    # Truly new string IS added with # ADDED: header
    assert (
        "    # ADDED:\n"
        "    # game/game/ui.rpy:35\n"
        '    old "Brand new button"\n'
        '    new "Brand new button"'
    ) in merged


def test_merge_dry_run_does_not_modify_file(tmp_path: Path) -> None:
    dir1 = """# game/akane_events.rpy:10
translate ukrainian label_1111:

    # a "Hello"
    a "Привіт"
"""
    dir2 = """# game/akane_events.rpy:12
translate ukrainian label_1111:

    # a "Hello"
    a "Hello"
"""
    after, stats = _run_merge(tmp_path, dir1, dir2, dry_run=True)
    assert stats.file_modified is True
    assert stats.dialogues_positions_updated == 1
    assert after == dir1


def test_merge_appends_strings_section_when_missing_in_dir1(tmp_path: Path) -> None:
    dir1 = """# game/akane_events.rpy:10
translate ukrainian label_1111:

    # a "Hello"
    a "Привіт"
"""
    dir2 = """# game/akane_events.rpy:10
translate ukrainian label_1111:

    # a "Hello"
    a "Hello"

translate ukrainian strings:

    # game/akane_events.rpy:20
    old "Continue"
    new "Continue"
"""
    merged, stats = _run_merge(tmp_path, dir1, dir2)
    assert stats.strings_added == 1
    assert "translate ukrainian strings:" in merged
    assert (
        '    # ADDED:\n    # game/akane_events.rpy:20\n    old "Continue"\n    new "Continue"'
        in merged
    )


def test_merge_strings_without_position_comments(tmp_path: Path) -> None:
    dir1 = """translate ukrainian strings:

    old "Play"
    new "Грати"

    old "Settings"
    new "Налаштування"

    old "Old item"
    new "Старий пункт"

    old "Save game now"
    new "Зберегти гру зараз"
"""
    dir2 = """translate ukrainian strings:

    old "Play"
    new "Play"

    # game/game/ui.rpy:12
    old "Settings"
    new "Settings"

    old "Save the game now"
    new "Save the game now"

    old "Continue"
    new "Continue"
"""
    merged, stats = _run_merge(tmp_path, dir1, dir2)

    assert stats.file_modified is True
    assert stats.strings_unchanged == 2
    assert stats.strings_positions_updated == 1
    assert stats.strings_changed == 1
    assert stats.strings_added == 1
    assert stats.strings_removed == 1

    # Without comment in both dirs: kept as-is
    assert '    old "Play"\n    new "Грати"' in merged
    # Comment added when present only in dir2
    assert '    # game/game/ui.rpy:12\n    old "Settings"\n    new "Налаштування"' in merged
    # Removed without comment
    assert '    # REMOVED:\n    # old "Old item"\n    # new "Старий пункт"' in merged
    # Changed without comment
    assert (
        '    # CHANGED: "Save game now", "Зберегти гру зараз"\n'
        '    old "Save the game now"\n'
        '    new "Save the game now"'
    ) in merged
    # Added without comment
    assert '    # ADDED:\n    old "Continue"\n    new "Continue"' in merged

    # Idempotency check
    merged_again, stats_again = _run_merge(tmp_path, merged, dir2)
    assert merged_again == merged
    assert stats_again.file_modified is False


def test_merge_strings_keeps_dir1_order_unless_sort_strings_enabled(tmp_path: Path) -> None:
    dir1 = """translate ukrainian strings:

    old "Second"
    new "Другий"

    old "First"
    new "Перший"
"""
    dir2 = """translate ukrainian strings:

    old "First"
    new "First"

    old "New"
    new "New"

    old "Second"
    new "Second"
"""
    merged_default, _ = _run_merge(tmp_path, dir1, dir2, sort_strings=False)
    assert (
        merged_default.index('old "Second"')
        < merged_default.index('old "First"')
        < merged_default.index('old "New"')
    )

    merged_sorted, _ = _run_merge(tmp_path, dir1, dir2, sort_strings=True)
    assert (
        merged_sorted.index('old "First"')
        < merged_sorted.index('old "New"')
        < merged_sorted.index('old "Second"')
    )
