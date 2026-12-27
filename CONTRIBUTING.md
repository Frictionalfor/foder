# Contributing to Foder

Thanks for your interest in contributing to Foder!

## Development setup

1. Fork and clone the repository:
   ```bash
   git clone https://github.com/Frictionalfor/foder.git
   cd foder
   ```

2. Create a virtual environment and install dev dependencies:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -e ".[dev]"
   ```

3. Run the unit test suite (no Ollama instance required):
   ```bash
   pytest tests/ -v
   ```

4. Check for critical lint issues:
   ```bash
   ruff check --select E9,F63,F7,F82 foder tests
   ```

5. Optional live integration tests (requires a running Ollama server):
   ```bash
   python3 tests/test_integration.py
   ```

## Commit and PR guidelines

- Use a descriptive branch name (e.g., `feat/native-tool-calling`, `fix/path-check`).
- Follow [Conventional Commits](https://www.conventionalcommits.org/) (`feat:`, `fix:`, `chore:`, `docs:`, `refactor:`, `test:`).
- Keep pull requests focused and include unit tests for behavior changes.
- Make sure CI passes across all supported Python versions (`3.10`–`3.13`).

## Adding a new tool

1. Create `foder/tools/<tool_name>.py` exposing `SCHEMA` and `execute(...) -> str`.
2. Validate file paths with `foder.security.validate_path` and shell commands with `foder.security.validate_command`.
3. Register the tool (and any helpful aliases) in `foder/tools/registry.py`.
4. Add unit tests in `tests/`.

## Adding a new skill

Add a JSON file under `skills/` matching the schema used by existing skills, then verify it loads via `/skills list`.
