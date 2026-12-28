# Technical Specification (`unusual-translate-utils`)

## 1. Overview

`unusual-translate-utils` is a Python CLI and Textual TUI toolkit for Ren'Py `.rpy` localization files. The distribution installs the `translate_utils` package under `src/translate_utils/` and tests under `tests/`.

Project metadata from `pyproject.toml`:
- Dynamic versioning via `setuptools_scm`, fallback `1.0.0`
- Requires Python `>=3.10`; `ruff` and `mypy` strict mode target `3.11`
- Runtime dependencies: `tabulate`, `rich`, `textual`, `rapidfuzz`, `requests`

Core workflows:
- `status`: per-file and global translation completion tracking
- `check`: grammar and style checks via a LanguageTool HTTP API
- `clean`: deduplicating UI `strings` entries whose original text already exists in dialogue blocks
- `compare`: comparing two translation directories and optionally updating `dir1` in place from `dir2`
- `sync`: syncing `# path:line` numbers and trailing dialogue suffixes (`with ...`, `nointeract`, `(what_args)`) from original game `.rpy` files

---

## 2. Entry Points & CLI Surface

Console scripts in `pyproject.toml` dispatch through `src/translate_utils/main.py` and `src/translate_utils/presentation/runners.py`.

| Script | Equivalent `gwt` subcommand | Handler | Purpose |
| :--- | :--- | :--- | :--- |
| `gwt` | no args | `Command.DEFAULT` -> `run_app` | Launch Textual TUI (`GWTranslateApp`) |
| `gwt-app` | `gwt app` | `run_app` | Launch Textual TUI (`GWTranslateApp`) |
| `gwt-clean` | `gwt clean` | `run_clean` | Clean duplicate `strings` entries in `.rpy` files |
| `gwt-compare` | `gwt compare` | `run_compare` | Compare two `.rpy` directories and optionally auto-merge |
| `gwt-status` | `gwt status` | `run_status` | Report translation progress and optionally update Markdown |
| `gwt-check` | `gwt check` | `run_check` | Run LanguageTool checks against `.rpy` files |
| `gwt-sync` | `gwt sync` | `run_sync` | Sync `# path:line` numbers and trailing dialogue suffixes from original `.rpy` files |

Non-obvious CLI argument behavior in `src/translate_utils/presentation/cli/args.py`:
- **`clean`**: `--clean-method` accepts `only_comment` default, `add_comment`, or `empty`. `--name` overrides the output path and is rejected if more than one `.rpy` file matches.
- **`compare`**: Defaults to `--clean-method only_comment`, `--minor-threshold 95.0`, and `--match-threshold 60.0`. `--auto` updates `dir1` in place from `dir2` (copies added files to `dir1`, leaves deleted files untouched and logs them). `--dry-run` previews `--auto` changes without writing files. `--sort-strings` reorders `strings:` entries to match `dir2` order (by default, existing `dir1` string order is kept and new `ADDED` strings are appended at the end).
- **`sync`**: Accepts `translation_target` and `original_target` (file/file, dir/dir, or translation file + original dir) plus `--dry-run`.
- **`status`**: Empty `filepaths` falls back to `settings.dir_for_translation`. `--update-readme` replaces content between `<!-- PROGRESS_START -->` and `<!-- PROGRESS_END -->`.
- **`check`**: Positional paths support optional `:lines` suffixes with Windows drive-letter handling, for example `script.rpy:10-50` or `dir:1-20,40-`. `--lines` takes global 1-based numbers or ranges (`42`, `10-50`, `10-`, `-50`). `--labels` filters by `script_label` or `script_label_script_hash`. Default LanguageTool URL is `http://localhost:8010/v2`, default language is `auto`, and CLI worker defaults are `--items-workers 4` and `--file-workers 4`.

---

## 3. Architecture & Behavioral Contracts

The codebase uses four layers under `src/translate_utils/`, entered through `src/translate_utils/main.py`:

### `core/`
- Holds domain entities (including `OriginalDialogueLine`), `Protocol` interfaces, `TranslationError` exception hierarchy, composable Specification rules (`&`, `|`, `~`), `TranslationCleaner`, and cleaning strategies (`add_comment`, `only_comment`, `empty`).
- `HasTargetAlphabetSpec` checks `not translated.isascii()`.
- `FileCheckResult.log_filename` uses `_specified.log` when `is_filtered=True`, otherwise `.log`.

### `services/`
- **`CleanupService`**: parses dialogues, builds `original_text -> tuple[script_position, ...]` reverse lookup, runs `TranslationCleaner`, and saves cleaned output.
- **`ProgressService`**: computes per-file dialogue and string progress, returning `None` for empty files.
- **`LanguageCheckService`**:
  1. Filters dialogues by `labels` and `line_ranges`, and strings by `line_ranges` and `disable_check_strings`.
  2. Keeps only items passing `TranslationValidator`.
  3. Strips Ren'Py tags, normalizes whitespace tokens `\n `, `\n`, `\t `, `\t`, `[[`, runs `StutterNormalizer`, replaces `[mc]` and `[name_form('<case>')]` via `NAME_FORM_MAP`, and posts text concurrently to LanguageTool.
  4. Suppresses client-side matches for lowercase words in `self._dicts` loaded from `translate_settings/lang_exceptions.txt`, `UPPERCASE_SENTENCE_START` caused by stripping a leading glued dash, and `COMMA_PARENTHESIS_WHITESPACE` covering symbol-only spans.
- **`BatchProgressOrchestrator` / `BatchLanguageCheckOrchestrator`**: run file-level work concurrently. Language checking displays a Rich progress bar, writes each file report as it finishes, and handles `KeyboardInterrupt` cancellation.
- **`CompareService`**: recursively partitions `.rpy` files into `added`, `deleted`, `changed`, and `identical`.
- **`StringDiff` / `DialogueSequenceDiff`**:
  - `StringDiff` matches exact keys as `UNCHANGED`, then runs `rapidfuzz.process.extractOne` with `fuzz.ratio`: `>= 95.0` -> `MINOR`, `>= 60.0` -> `MAJOR`, otherwise `REMOVED` or `ADDED`.
  - `DialogueSequenceDiff` runs `difflib.SequenceMatcher` on ordered `original_text` lists, classifying `equal` as `UNCHANGED`, `delete` as `REMOVED`, `insert` as `ADDED`, and greedy `rapidfuzz` pairing inside `replace` chunks.
- **`MergeService`**: `update_file_from_source` updates `dir1` (`target_filepath`) from `dir2` (`source_filepath`) in `dir2` order, returning `MergeStats` and supporting `dry_run`.
  - Dialogues: keeps `UNCHANGED` translations and suffixes while updating `# path:line` (preserving path prefix) and `translate <lang> <label>_<hash>:` (preserving `dir1`'s `<lang>`); replaces `MINOR`/`MAJOR` blocks with `dir2` blocks and prepends `# CHANGED: old_label_hash -> new_label_hash. "old_original", "old_translated"` only when translated (`old_translation` non-empty and `!= old_text`); comments `REMOVED` blocks with `# REMOVED:` header and `# ` per line anchored near their prior neighbor; inserts `ADDED` blocks with `# ADDED:` header and `dir1`'s `<lang>`.
  - Strings: keeps `UNCHANGED` translations and updates `# path:line` when present in `dir2`; replaces `MINOR`/`MAJOR` blocks with `# CHANGED: "old_original", "old_translated"` when translated; comments `REMOVED` blocks with `# REMOVED:`; inserts non-duplicate `ADDED` strings with `# ADDED:` header (skipping strings already present in other files of `dir1`); appends a new `translate <lang> strings:` section if missing in `dir1`. Keeps existing `dir1` string order by default (appending `ADDED` strings at the end); reorders to match `dir2` only when `sort_strings=True`. Preserves trivia and is idempotent. Retains legacy `apply_unchanged_translations` method.
- **`SyncService`**: `sync_file` matches translation dialogues against original script lines in order via `difflib.SequenceMatcher`, updates line numbers in `# path:line` (preserving path prefix), appends missing trailing suffixes (`with ...`, `nointeract`, `(what_args)`) before any inline `#` comment, and on suffix conflicts keeps the translation unchanged while appending `# ORIGINAL: <suffix>` (no braces, idempotent). Updates `# path:line` for `strings:` entries that already have a position comment by matching menu choices and `_("...")` in order; never appends `with` suffixes to `new "..."`. Supports `dry_run`.

### `infrastructure/`
- **`composition/factories.py`**: default wiring for cleaner, parser, progress counter, and validator (`IsSymbolOnlySpec(RenpyProcessor()) | (IsDifferentSpec() & HasTargetAlphabetSpec())`). `IsNotEmptySpec` and `NoMixedAlphabetsSpec` stay commented out as too strict.
- **`parsing/renpy/`**: defines `RE_TRANSLATE_CONFIG`, `RE_STRINGS_CONFIG`, `RE_SIMPLE_TAGS` (`\{.*?\}`), `RE_TAGS` (`\{.*?\}|\[.*?\]`), `RE_WORDS` (`\w+`), `NAME_FORM_MAP` with Ukrainian declensions of `"Гравець"` plus `"default"`, and line-span tracking parsers. `original_parser.py` provides quote-aware extraction of dialogue lines (`OriginalDialogueLine`), trailing suffixes, and `menu`/`_("...")` string positions from original game `.rpy` scripts.
- **`language_tools/`**:
  - `LanguageToolClient` uses a `requests.Session` posting to `<api_url>/check` with `max_retries=3`.
  - `StutterNormalizer` collapses 3+ repeated Cyrillic characters, strips leading and trailing glued dashes, and collapses hyphenated Cyrillic stutter prefixes while preserving capitalization.
- **`filesystem/`**: `read_renpy_file` and `write_renpy_file` use `utf-8-sig`; JSON helpers use `utf-8`; `gather_extension_files` deduplicates by resolved path and sorts by `.name`.
- **`caching/`**: `CachedFileReader` caches by resolved `Path` and `st_mtime`, raising `TranslationReadError` on `OSError`.
- **`reporting/`**: `LanguageCheckLogReporter` writes ASCII underline markers: `~` misspelling, `-` grammar, `^` style, `+` typography/whitespace, `*` fallback.
- **`logging/`**: `setup_logging` configures UTF-8 stdout plus timestamped log files and prunes old logs once count reaches `max_files=10`.

### `presentation/`
- CLI handlers live in `presentation/cli/`; `diff_render.py` implements a Rich `Utf8Pager` word-level diff renderer that is currently commented out in `compare_dirs.py`.
- Rich terminal tables and GitHub-flavored Markdown tables via `tabulate` live in `presentation/visualize/`.
- Textual TUI (`presentation/ui/`) hosts `StatusTab` polling `dir_for_translation` every 30s by latest `.rpy` mtime, `CleanTab` for single-file cleanup, minimal stubs for `CompareTab` and `TranslateTab`, and an unwired `compare_tab_try.py` prototype. Active tab persists via `save_active_tab`.

---

## 4. Configuration & Runtime State

`initialize_config(project_root=None)` defaults to `Path.cwd()` and manages two gitignored directories:
- `translate_settings/settings.json`: stores `dir_for_translation` and `active_tab`. When `dir_for_translation` matches `root / "game" / "tl" / "ukrainian"`, `Settings.to_dict()` serializes it as `null`.
- `translate_settings/lang_exceptions.txt`: local user list of character names, interjections, and terms ignored client-side during LanguageTool checks.
- `translate_logs/`:
  - `common_logs/`: timestamped run logs, capped at 10 files
  - `check_logs/`: `<stem>.log` or `<stem>_specified.log`
  - `compare_logs/`: `_GLOBAL.log` and `<stem>.log`

---

## 5. Known Bugs, Incomplete Features & Gaps

1. **Crash in `DialogueTerminalReport`**: `_create_empty_table` defines 6 columns including `Char`, while `_populate_table_rows` passes only 5 values to `table.add_row`.
2. **Broken VS Code button and platform assumptions in `CleanTab`**: `self.cleaned_file_path` stays `""` after cleanup so clicking `#btn_vscode` does nothing even when enabled. Top-level `tkinter` imports fail without Tk installed, and `code.cmd` is Windows-specific.
3. **Unimplemented TUI tabs**: `CompareTab` and `TranslateTab` are minimal stubs with dead buttons. `compare_tab_try.py` is an unwired prototype showing literal `"text"` instead of file contents.
4. **`CompareService` flaws**: accepts and stores `file_cleaner` without using it; compares raw `TranslationsDicts` equality so pure line-number shifts mark unchanged files as `changed`; calls `read_renpy_file` without `FileError` handling.
5. **CLI arg typing and filtering edge cases**:
   - `CleanupRepeatsArgs.filepaths` and `CheckTranslationProgressArgs.filepaths` are typed `str | None`, while `argparse` populates `list[str]`.
   - `clean_method` in `CleanupRepeatsArgs` and `CompareDirsArgs` is parsed as `str` and bypasses `mypy` via `vars(namespace)`.
   - `check_language_parse_args` silently ignores `:lines` suffixes for non-existent paths.
   - `LanguageCheckService` overrides `--disable-check-strings` whenever `line_ranges` is non-empty.
6. **Language check and reporting bugs**:
   - `LanguageCheckService._check_single_item` instantiates a new `RenpyProcessor()` on every `COMMA_PARENTHESIS_WHITESPACE` match instead of reusing `self._processor`.
   - `LanguageCheckLogReporter` keys rules by `ReplacementEntity(global_offset, word)`, overwriting earlier rules on the same span, and misspells `"Recomendation:"`.
   - `LanguageToolClient` sizes `pool_connections` and `pool_maxsize` to `max_workers` squared, which allocates 400 connections when `max_workers` is 20.
   - Verify `--dicts` handling before modifying it: previous docs disagreed on whether it is forwarded only to LanguageTool or merged into `self._dicts` alongside `lang_exceptions.txt`.
   - Verify `item_workers` defaults: `check_language_parse_args` defaults to `4`, while earlier roadmap notes flagged `LanguageCheckService` defaulting to `20`.
7. **Missing global dialogue/string totals**: `ProgressMarkdownReport` and `ProgressTerminalReport` output `"-"` for global Dialogues and Strings counts instead of summing per-file values.
8. **Parser constraints**: `RegexStringParser` keys `ui_strings` by `old` text, overwriting duplicate keys present before cleanup. `RE_TRANSLATE_CONFIG` requires `# <path>.rpy:<line>` and single-line double-quoted strings rather than triple-quoted multiline blocks.
9. **`StatusTab` cache reset**: `refresh_data()` creates a fresh `CachedFileReader` on each call, throwing away cached mtime entries between refreshes.
10. **Unwired code and missing `README.md`**: `diff_render.py` is commented out in `compare_dirs.py`. `pyproject.toml` declares `readme = "README.md"`, but no `README.md` exists at the repository root.
11. **Sparse test coverage**: automated tests cover `core/entities.py`, `core/rules.py`, `infrastructure/parsers/test_regexes.py`, `services/test_merge_service.py`, and `services/test_sync_service.py`. Other services, orchestrators, CLI parsing, `StutterNormalizer`, `LanguageToolClient`, filesystem helpers, caching, reporters, and TUI code have no automated tests.