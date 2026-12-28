from pathlib import Path

from translate_utils.infrastructure.parsing.renpy.original_parser import (
    parse_original_dialogue_lines,
    parse_original_string_positions,
)
from translate_utils.services.sync_service import SyncService


def test_parse_original_dialogue_lines_handles_extras_and_skips_non_dialogue() -> None:
    script = """label akane_intro:
    # comment with "quoted" text
    scene bg room with fade
    play music "bgm.ogg"
    $ x = "not dialogue"
    akane "Hello!" with vpunch
    akane happy "Nice to see you" (color="#ff0000") with dissolve # inline comment
    akane "No interact" nointeract
    "Narrator line" with hpunch
    "Dynamic" "Who are you?" with flash
    menu:
        "Choice A":
            jump a_label
    text = _("UI label")
    akane "Escaped \\"quote\\" here"
"""
    lines = parse_original_dialogue_lines(script)
    assert [
        (line.line_number, line.character, line.original_text, line.suffix) for line in lines
    ] == [
        (6, "akane", "Hello!", "with vpunch"),
        (7, "akane happy", "Nice to see you", '(color="#ff0000") with dissolve'),
        (8, "akane", "No interact", "nointeract"),
        (9, None, "Narrator line", "with hpunch"),
        (10, '"Dynamic"', "Who are you?", "with flash"),
        (15, "akane", 'Escaped \\"quote\\" here', ""),
    ]

    str_positions = parse_original_string_positions(script)
    assert str_positions == [
        ("Choice A", 12),
        ("UI label", 14),
    ]


def test_sync_service_updates_line_numbers_adds_suffixes_and_marks_conflicts(
    tmp_path: Path,
) -> None:
    orig_script = """label akane_intro:
    scene bg room
    pause 1.0
    akane "Line one" with vpunch
    akane "Line two" with dissolve
    akane "Line three" nointeract
    akane "Line four" (what_size=30) with flash
    menu:
        "Go left":
            pass
"""
    tl_script = """# game/game/akane_events.rpy:1
translate ukrainian akane_intro_1111:

    # akane "Line one"
    akane "Рядок один"

# game/game/akane_events.rpy:2
translate ukrainian akane_intro_2222:

    # akane "Line two"
    akane "Рядок два" with hpunch

# game/game/akane_events.rpy:3
translate ukrainian akane_intro_3333:

    # akane "Line three"
    akane "Рядок три" # translator note

# game/game/akane_events.rpy:4
translate ukrainian akane_intro_4444:

    # akane "Line four"
    akane "Рядок чотири" (what_size=30) with flash

translate ukrainian strings:

    # game/game/akane_events.rpy:99
    old "Go left"
    new "Йти ліворуч"
"""
    orig_file = tmp_path / "orig.rpy"
    tl_file = tmp_path / "tl.rpy"
    orig_file.write_text(orig_script, encoding="utf-8-sig")
    tl_file.write_text(tl_script, encoding="utf-8-sig")

    def _writer(filepath: str | Path, content: str) -> None:
        Path(filepath).write_text(content, encoding="utf-8-sig")

    service = SyncService(
        file_reader=lambda p: Path(p).read_text(encoding="utf-8-sig"),
        file_writer=_writer,
        parse_original_dialogues=parse_original_dialogue_lines,
        parse_original_strings=parse_original_string_positions,
    )
    stats = service.sync_file(tl_file, orig_file)
    updated = tl_file.read_text(encoding="utf-8-sig")

    assert stats.file_modified is True
    assert stats.dialogues_matched == 4
    assert stats.positions_updated == 4
    assert stats.suffixes_added == 2
    assert stats.conflicts == 1
    assert stats.string_positions_updated == 1

    # Line numbers updated while keeping prefix
    assert "# game/game/akane_events.rpy:4\ntranslate ukrainian akane_intro_1111:" in updated
    assert "# game/game/akane_events.rpy:5\ntranslate ukrainian akane_intro_2222:" in updated
    assert "# game/game/akane_events.rpy:6\ntranslate ukrainian akane_intro_3333:" in updated
    assert "# game/game/akane_events.rpy:7\ntranslate ukrainian akane_intro_4444:" in updated
    assert '# game/game/akane_events.rpy:9\n    old "Go left"' in updated

    # Missing suffix added
    assert 'akane "Рядок один" with vpunch' in updated
    # Missing suffix added BEFORE existing inline comment
    assert 'akane "Рядок три" nointeract # translator note' in updated
    # Conflict keeps existing suffix and appends # ORIGINAL: without braces
    assert 'akane "Рядок два" with hpunch # ORIGINAL: with dissolve' in updated
    # Matching suffix untouched
    assert 'akane "Рядок чотири" (what_size=30) with flash\n' in updated

    # Idempotency check
    stats_again = service.sync_file(tl_file, orig_file)
    assert stats_again.file_modified is False
    assert tl_file.read_text(encoding="utf-8-sig") == updated


def test_sync_service_dry_run_does_not_write(tmp_path: Path) -> None:
    orig_file = tmp_path / "orig.rpy"
    tl_file = tmp_path / "tl.rpy"
    orig_content = 'label start:\n    a "Hi" with vpunch\n'
    tl_content = (
        '# game/a.rpy:99\ntranslate ukrainian start_1111:\n\n    # a "Hi"\n    a "Привіт"\n'
    )
    orig_file.write_text(orig_content, encoding="utf-8-sig")
    tl_file.write_text(tl_content, encoding="utf-8-sig")

    def _writer(filepath: str | Path, content: str) -> None:
        Path(filepath).write_text(content, encoding="utf-8-sig")

    service = SyncService(
        file_reader=lambda p: Path(p).read_text(encoding="utf-8-sig"),
        file_writer=_writer,
        parse_original_dialogues=parse_original_dialogue_lines,
    )
    stats = service.sync_file(tl_file, orig_file, dry_run=True)

    assert stats.file_modified is True
    assert stats.positions_updated == 1
    assert stats.suffixes_added == 1
    assert tl_file.read_text(encoding="utf-8-sig") == tl_content


def test_sync_service_ignores_strings_without_position_comment(tmp_path: Path) -> None:
    orig_file = tmp_path / "orig.rpy"
    tl_file = tmp_path / "tl.rpy"
    orig_content = 'label start:\n    menu:\n        "Continue":\n            pass\n'
    tl_content = 'translate ukrainian strings:\n\n    old "Continue"\n    new "Продовжити"\n'
    orig_file.write_text(orig_content, encoding="utf-8-sig")
    tl_file.write_text(tl_content, encoding="utf-8-sig")

    def _writer(filepath: str | Path, content: str) -> None:
        Path(filepath).write_text(content, encoding="utf-8-sig")

    service = SyncService(
        file_reader=lambda p: Path(p).read_text(encoding="utf-8-sig"),
        file_writer=_writer,
        parse_original_dialogues=parse_original_dialogue_lines,
        parse_original_strings=parse_original_string_positions,
    )
    stats = service.sync_file(tl_file, orig_file)

    assert stats.file_modified is False
    assert stats.string_positions_updated == 0
    assert tl_file.read_text(encoding="utf-8-sig") == tl_content
