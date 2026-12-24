# ADR-001: Run format

- Status: **Accepted** on 2026-12-23
- Date: 2026-12-23
- Amended on 2026-12-23 for v0.2: runs are written while they happen (schema version 2)

## Context

A recorded run should live in a git repository next to the code it describes. People
must be able to read it in a pull request, and the tool must notice if it was changed.

## Decision

### Layout

```text
.replaydeck/
  runs/
    weather-baseline/       # the run name, chosen by you
      manifest.json         # summary, schema version, integrity hash
      calls.jsonl           # one line per call, in order
```

There is no database, index or server. Deleting a run is deleting its folder. Run names
use only lowercase letters, digits, `.`, `_` and `-`, so they are safe as folder names on
every system.

### One line per call

Each line of `calls.jsonl` is one completed call to a model or a tool. The alternative, one
line per streamed fragment, would turn a short answer into hundreds of lines and make git
diffs unreadable.

| Field | Meaning |
|---|---|
| `seq` | Position in the run, starting at 0 |
| `kind` | `llm` or `tool` |
| `name` | Provider name (`openai_compat`, `ollama`) or tool name |
| `request` | What was sent, after redaction: path and full JSON body for a model (model, messages, tools, sampling settings); arguments for a tool |
| `request_hash` | Hash of `name` and `request` |
| `outcome` | What came back, after redaction: a response, a list of stream events, a tool result, or an error |
| `outcome_hash` | Hash of `outcome` |
| `summary` | For models: text, tool calls, token usage and finish reason in one common shape |
| `attempt` | 1 normally; 2 or more when the same request is retried after a failure |
| `started_at`, `duration_ms` | Timing. Information only, never used for matching |

`outcome` is the source of truth for replay. `summary` exists so that people and the diff do
not need to understand each provider's format.

### Manifest

`manifest.json` holds `schema_version`, the run name, creation time, the replaydeck version, the
models used, the number of calls, token totals, redaction counts by rule (never the removed
values), a fingerprint of the redaction rules, user metadata, and `content_hash`. Version 2 adds:

| Field | Meaning |
|---|---|
| `status` | `complete`, or `partial` while recording and after a crash |
| `stopped_by` | For a partial run: the error that ended it, if there was time to write it |
| `derived_from` | For a simulation or a fork: its source, edits and starting point (see ADR-003) |

While a run is being recorded only `call_count` is kept up to date. `content_hash` is `null` until the
end. When a partial run is loaded, its totals are calculated from the calls that are there.

### Hashing

- Hashes are SHA-256 over *canonical JSON*: sorted keys, no extra spaces, UTF-8, and no `NaN` or
  `Infinity`.
- `content_hash` covers every record in order, including summaries and timing. It is computed
  from parsed records, not raw file bytes, so git changing line endings on Windows does not look
  like tampering.
- Hashes are computed **after** redaction, so a hash never reveals anything about a removed secret.

The hashes detect accidents and casual edits. They are **not signatures**: someone who edits a
run can also recompute its hashes. Git history and code review are the protection against that.

### Safe writes

- Everything passes through redaction before the storage layer sees it.
- Calls are added to `calls.jsonl` as they finish. ADR-002 describes what is left after a crash.
- Re-recording a complete run is done in a separate folder, `NAME.partial`, which replaces the old run only
  when the new one is complete. A failed re-recording therefore never damages the existing baseline.
- The manifest, and a `calls.jsonl` that has to be rewritten, are written to a temporary file and then
  renamed, so neither can be left half-written.
- An existing run is not overwritten unless that is requested explicitly.

### Versions

`schema_version` starts at `1`. A reader refuses versions it does not know, with a clear message.
Any change that would make an old reader misread a file increases the number.

| Version | Written by | Change |
|---|---|---|
| 1 | 0.1 | First version. Always a complete run. |
| 2 | 0.2 | Adds `status`, `stopped_by` and `derived_from`. `content_hash` can be `null` in a partial run. |

replaydeck 0.2 reads both and writes version 2. Version 1 files are not changed when they are read.

**Migration policy.** Every release reads all earlier versions, so there is nothing to convert, and committed
runs do not have to be recorded again. A run that is recorded again gets the current version. The example runs in
this repository stay in version 1, so our tests notice if reading it ever breaks. If a version ever has to be
dropped, the release before it will offer a converter and announce it in the changelog.

## Alternatives considered

- **SQLite:** quick to query, but it cannot be reviewed or merged in git.
- **YAML:** pleasant to read, but has several ways to write one value and needs another
  dependency. AgentTape already serves people who prefer it.
- **Separate content-addressed blobs:** avoids repeating long conversations, but a reviewer
  would have to follow hashes to read a run.

## Consequences

- Models are sent the whole conversation at every step, so file size grows roughly with the
  square of the conversation length. That is fine for test-sized runs, not for production logging.
- Prompts and outputs are committed as readable text. Redaction reduces the risk but cannot
  guarantee that a run is safe to publish (see `SECURITY.md`).
