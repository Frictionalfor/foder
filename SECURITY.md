# Security Policy

## Scope and threat model

Foder runs locally and executes file edits and shell commands requested by the model you configure.

- **Path jailing:** File tools call `foder.security.validate_path()` to ensure resolved paths stay inside the active workspace directory.
- **Command guardrails:** `foder.security.validate_command()` blocks known destructive command patterns, and risky commands are intended to be reviewed before execution.
- **Not an OS sandbox:** `shell_exec` executes via the local shell under your user account. Do **not** treat the command blocklist as a security boundary against adversarial prompts or untrusted repositories. When running untrusted code, use a container, VM, or restricted user account.

## Supported versions

| Version | Supported |
| --- | --- |
| `0.2.x` (`main`) | Yes |

## Reporting a vulnerability

Please do **not** open a public issue for security vulnerabilities.

Instead, report vulnerabilities privately via GitHub Security Advisories:
https://github.com/Frictionalfor/foder/security/advisories/new

Include reproduction steps, affected version/commit, and potential impact. We aim to acknowledge reports within 72 hours.
