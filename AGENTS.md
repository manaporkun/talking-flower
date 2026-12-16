# Repository Guidelines

## Local Shell Script Checks

After modifying any script in `scripts/`, run local syntax and static analysis checks from the repository root:

```bash
bash -n scripts/*.sh
shellcheck scripts/*.sh
```

ShellCheck reads `.shellcheckrc` at the repository root (`shell=bash`, `severity=style`). All scripts in `scripts/` must pass both checks with zero warnings and zero errors.
