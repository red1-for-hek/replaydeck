# Changelog

This project follows [Semantic Versioning](https://semver.org). Before 1.0, minor versions may contain
breaking changes.

## 0.1.0 - unreleased

First version.

### Added

- Record model calls (OpenAI-style chat completions and Ollama chat) and tool calls, including streaming,
  retries and errors, into JSONL files with a manifest.
- Replay without network access. Changed requests and edited files raise `DriftError`.
- Diff that separates the step where behavior changed from later consequences, as text or JSON.
- Redaction of common secrets and email addresses before anything is written.
- `record`, `replay`, `diff` and `inspect` commands, and a pytest marker with `--tape-update`.
