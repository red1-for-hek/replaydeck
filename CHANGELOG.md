# Changelog

This project follows [Semantic Versioning](https://semver.org). Before 1.0, minor versions may contain
breaking changes.

## 0.2.0 - unreleased

### Added

- `stubs`: copy a run with an edited tool result, labelled as a simulation.
- `fork` and `replaydeck.fork()`: repeat the start of a run and continue with a live model. Also continues a
  crashed run.
- `canary plant` and `canary check`: test whether an agent repeats an instruction hidden in a tool result.
- `matrix`: record one program with several models and compare them.
- `gate`: a drift budget for two runs or for all runs against another git commit, with JSON, Markdown and SARIF
  reports, and a GitHub Action.
- Estimated cost in `diff`, `gate` and `matrix`, from a price file you provide.
- `export` and `import` of `.tape` bundles; `redact-check` and `doctor`.
- `diff COMMIT:RUN RUN` reads a run from git.
- Anthropic Messages and OpenAI Responses APIs, clients for `httpx2`, and `McpTools` for MCP servers.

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
