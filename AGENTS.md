# Repository Agent & Developer Guidelines

This file documents local development, linting, formatting, and pre-commit workflows for `talking-flower`.

> **Note:** Do not confuse this root `AGENTS.md` with `character/AGENTS.md`. `character/AGENTS.md` is the Flowey persona workspace file copied onto the Raspberry Pi by `deploy.sh` and must not be modified for developer tooling changes.

## Local Tooling Setup

Development tools (`ruff` and `pre-commit`) are intentionally **not** listed in `voice-assistant/requirements.txt` so that `scripts/setup.sh` keeps the Raspberry Pi Zero 2 WH runtime virtual environment lean.

Install them in your local development environment (for example, via `pipx`, `uv tool`, or a separate dev virtual environment):

```bash
# Example using uv or pip in a local dev environment
pip install pre-commit ruff
```

Install the Git pre-commit hooks once per clone:

```bash
pre-commit install
```

## Verification Commands

All Python lint and format rules are defined in the root `pyproject.toml`. Run the following commands from the repository root before committing or opening a pull request:

```bash
# Run all configured pre-commit hooks across the entire repository
pre-commit run --all-files

# Run Ruff linter on voice-assistant/
ruff check voice-assistant

# Verify Ruff formatting on voice-assistant/
ruff format --check voice-assistant
```

To auto-format Python files locally:

```bash
ruff format voice-assistant
```
