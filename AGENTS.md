# AGENTS.md

`unusual-translate-utils` (CLI `gwt`, package `translate_utils`) is a Python CLI and Textual TUI toolkit for managing Ren'Py `.rpy` localization files, primarily built for Ukrainian translation workflows.

Core commands: `gwt` / `gwt-app` (TUI), `gwt-status` / `gwt status`, `gwt-check` / `gwt check`, `gwt-clean` / `gwt clean`, `gwt-compare` / `gwt compare`, and `gwt-sync` / `gwt sync`.

## Read Next

- **[specs.md](specs.md)**: Architecture contracts, CLI behavior, runtime config quirks, and known bugs or gaps. Check its Known Bugs section before modifying existing CLI parsing, compare, reporting, or TUI code.

## Development Commands

Use `uv run --no-sync` locally on Windows. Run lint, format check, `mypy`, and `pytest` after code changes:

```powershell
# Run tests
uv run --no-sync pytest

# Run tests with line-level coverage
uv run --no-sync pytest --cov=src --cov-report=term-missing

# Lint, format check, and strict typecheck across src/ and tests/
uv run --no-sync ruff check .
uv run --no-sync ruff format . --diff
uv run --no-sync mypy

# Auto-fix lint and formatting
uv run --no-sync ruff check . --fix
uv run --no-sync ruff format .
```

CI in `.github/workflows/test_code.yml` runs `make check` and `make test-cov` on Python `3.10`. Do not assume `make` is available locally on Windows. `pyproject.toml` requires Python `>=3.10`, while `[tool.ruff]` and `[tool.mypy]` target `py311` / `3.11`; avoid Python 3.11-only stdlib features such as `enum.StrEnum` and keep using `str, Enum`.

## Architecture & Dependency Rules

Source lives under `src/translate_utils/`:

1. **`main.py`** — Package entry point dispatching CLI subcommands and console scripts.
2. **`core/`** — Domain entities, `Protocol` interfaces, Specification rules, cleaner, cleaning strategies, and domain exceptions.
   - Keep `core/` free of filesystem I/O, HTTP, Rich/Textual UI, and concrete Ren'Py regexes.
3. **`services/`** — Application use-case services, concurrent batch orchestrators, mappers, and ports.
   - New code should depend on `core` protocols and entities instead of concrete I/O or UI libraries. Existing files `orchestrators.py`, `language_check_service.py`, `merge_service.py`, and `sync_service.py` import `rich.progress`, `LanguageToolClient`, or `infrastructure/parsing/renpy/` helpers directly; leave those imports alone during unrelated changes.
4. **`infrastructure/`** — Concrete adapters for composition factories, Ren'Py parsing, LanguageTool HTTP client and normalizers, filesystem I/O and config, mtime caching, progress counting, reporting, and logging.
5. **`presentation/`** — Entry runners, CLI argument parsing and handlers, Rich/Markdown renderers, and Textual TUI.

## Key Conventions & Gotchas

- **File encoding**: All `.rpy` files and text logs are read and written with `utf-8-sig` via `ENCODING_RENPY` in `infrastructure/filesystem/io.py`. JSON settings use `utf-8`.
- **Runtime state directories**: `initialize_config()` defaults to `Path.cwd()` and creates gitignored `translate_settings/` and `translate_logs/` directories.
- **Default path serialization**: `Settings.to_dict()` writes `dir_for_translation` as `null` when it equals `root / "game" / "tl" / "ukrainian"`.
- **Dialogue vs. string regexes**: `RE_TRANSLATE_CONFIG` requires a preceding `# <path>.rpy:<line>` comment and matches only single-line double-quoted dialogue. `RE_STRINGS_CONFIG` matches indented `old` / `new` pairs with matching indentation and supports both `"` and `"""`.
- **Validation defaults**: `create_default_validator()` uses `IsSymbolOnlySpec(processor) | (IsDifferentSpec() & HasTargetAlphabetSpec())`. `IsNotEmptySpec` and `NoMixedAlphabetsSpec` in `core/rules.py` are intentionally commented out in `factories.py` as too strict; do not enable them unless asked.