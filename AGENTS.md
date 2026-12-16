# AGENTS.md

Repository instructions for contributors and coding agents working on `talking-flower`.

> **Note:** This root `AGENTS.md` documents developer and CI workflows only. Do **not** modify or replace `character/AGENTS.md` unless you are intentionally updating Flowey's PicoClaw persona prompt (synced by `deploy.sh`).

## Local Verification (CI Parity)

Run these commands from the repository root before opening a pull request or pushing to `main`. They match every step in `.github/workflows/ci.yml` and run in strict mode (non-zero exit on any error) without requiring Raspberry Pi GPIO hardware, audio devices, or API keys.

### 1. System & Python Dependencies

Install system dependencies (Debian/Ubuntu/Raspberry Pi OS) and Python packages (Python 3.11+):

```bash
sudo apt-get update -qq
sudo apt-get install -y -qq portaudio19-dev shellcheck
python3 -m pip install --upgrade pip
python3 -m pip install -r voice-assistant/requirements.txt ruff
```

### 2. Python Lint & Bytecode Compile Check

```bash
ruff check voice-assistant/
python3 -m py_compile voice-assistant/voice_assistant.py voice-assistant/idle_chatter.py
```

### 3. Shell Script Syntax & Lint Check

```bash
bash -n deploy.sh scripts/cleanup.sh scripts/setup.sh scripts/start.sh scripts/wifi-watchdog.sh
shellcheck deploy.sh scripts/cleanup.sh scripts/setup.sh scripts/start.sh scripts/wifi-watchdog.sh
```

### 4. Systemd Unit File Validation

Validates INI syntax and required `[Unit]`, `[Service]`, and `[Install]` directives without requiring Raspberry Pi host paths (such as `%h/picoclaw`) to exist locally:

```bash
python3 -c '
import configparser, pathlib, sys

required = {
    "Unit": ("Description",),
    "Service": ("ExecStart",),
    "Install": ("WantedBy",),
}

for path in sys.argv[1:]:
    cp = configparser.ConfigParser(interpolation=None, strict=True)
    cp.optionxform = str
    with pathlib.Path(path).open(encoding="utf-8") as fh:
        cp.read_file(fh)
    for section, keys in required.items():
        if not cp.has_section(section):
            raise SystemExit(f"{path}: missing [{section}] section")
        for key in keys:
            if not cp.get(section, key, fallback="").strip():
                raise SystemExit(f"{path}: missing or empty {key} in [{section}]")
    print(f"OK: {path}")
' systemd/picoclaw-gateway.service systemd/talking-flower.service
```
