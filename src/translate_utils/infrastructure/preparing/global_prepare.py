from pathlib import Path

from translate_utils.core.entities import DialogueLine
from translate_utils.infrastructure.composition.factories import create_default_parser
from translate_utils.infrastructure.filesystem.io import read_renpy_file


def prepare_global_dialogues_and_strings(
    paths: list[Path],
) -> tuple[dict[Path, dict[str, DialogueLine]], dict[Path, dict[str, str]]]:
    _dialogues: dict[Path, dict[str, DialogueLine]] = {}
    _strings: dict[Path, dict[str, str]] = {}

    parser = create_default_parser()

    for filepath in paths:
        _file_text = read_renpy_file(filepath)
        translations_dicts = parser(_file_text)
        _dialogues[filepath] = translations_dicts.dialogues
        _strings[filepath] = translations_dicts.strings
    return _dialogues, _strings
