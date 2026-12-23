# ADR-001: Run format

- Status: **Accepted** on 2026-12-23
- Date: 2026-12-23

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
values), a fingerprint of the redaction rules, user metadata, and `content_hash`.

A manifest is written last. A run folder without one is incomplete and cannot be replayed.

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
- Calls are kept in memory while recording. When the session ends successfully, the run is written
  to a temporary folder and moved into place. A failed re-recording therefore never damages the
  existing baseline, and a program that crashes leaves no run behind.
- An existing run is not overwritten unless that is requested explicitly.

### Versions

`schema_version` starts at `1`. A reader refuses versions it does not know, with a clear message.
Any change that would make an old reader misread a file increases the number. A migration policy
is planned for v0.3.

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
  guarantee that a run is safe to publish (see `SECURITY.md`, added with the code).
