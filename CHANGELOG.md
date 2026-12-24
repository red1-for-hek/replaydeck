# Changelog

This project follows [Semantic Versioning](https://semver.org). Before 1.0, minor versions may contain
breaking changes.

## 0.2.0 - unreleased

### Changed

- **Recording is crash-safe.** Each call is written as soon as it finishes. A program that fails leaves a
  *partial* run instead of nothing. Replay of a partial run raises the new `PartialRunError` when the recorded
  calls are used up, and the diff shows where recording stopped.
- Runs use schema version 2. Version 1 runs can still be read. replaydeck 0.1 refuses version 2 with a clear
  message.
- The JSON diff report has `report_version` 2, with `comparable`, `status`, `stop_reason` and the cause
  `truncated`.

## 0.1.0 - 2026-12-23

First version.

### Added

- Record model calls (OpenAI-style chat completions and Ollama chat) and tool calls, including streaming,
  retries and errors, into JSONL files with a manifest.
- Replay without network access. Changed requests and edited files raise `DriftError`.
- Diff that separates the step where behavior changed from later consequences, as text or JSON.
- Redaction of common secrets and email addresses before anything is written.
- `record`, `replay`, `diff` and `inspect` commands, and a pytest marker with `--tape-update`.
