# ADR-002: Determinism contract

- Status: **Accepted** on 2026-12-23
- Date: 2026-12-23

## The promise, in one paragraph

Replay returns the **recorded outputs for the recorded inputs**, in the recorded order, without
contacting a model. It does not ask the model again, and it says nothing about what the model would
answer today. If your code sends something different from what was recorded, replay tells you
instead of guessing.

## How calls are captured

Two small hooks, both active only while a session is open:

1. **Model calls:** `replaydeck.http_client()` returns an `httpx` client that you pass to your
   existing SDK, for example `OpenAI(http_client=replaydeck.http_client())`.
2. **Tools:** `@replaydeck.tool` on any function that touches the outside world.

Hooking at the HTTP layer means that streaming and SDK retries are captured as they really happen.
A prototype confirmed that the approach works with the `openai` 3.76.1 and `ollama` 0.6.5 clients.

The active session belongs to the whole process, not one thread. Otherwise a worker thread could
silently make a live call during replay. Only one session can be open at a time.

## Record

- Every model and tool call gets the next sequence number when it **starts**.
- The complete request body is stored, including sampling settings such as `temperature` and `seed`.
- Request headers are never stored, because they carry API keys.
- Secrets and email addresses are replaced with labels such as `[REDACTED:openai-key]` before hashing
  and writing. A secret split across stream fragments is also caught.
- Your program receives the original, unredacted response while recording.
- Unsupported endpoints raise an error, so a run is never silently incomplete. v0.1 supports
  OpenAI-style `/chat/completions` and Ollama `/api/chat`.
- Tool arguments and results must be plain JSON data. A tuple, for example, would come back as a list,
  so it is rejected during recording instead of behaving differently on replay.

## Replay

The *n*-th live call is compared with the *n*-th recorded call. The live request is redacted in the
same way and then hashed.

| Situation | `strict` (default) | `fuzzy` |
|---|---|---|
| Request matches | Recorded outcome | Recorded outcome |
| Same kind and name, different content | `DriftError` | Recorded outcome, and the drift is reported |
| Different kind or tool, or an extra call | `DriftError` | `DriftError`; there is no sensible answer to give |
| Program ends before using every record | `DriftError` | Reported |
| Files do not match their hashes | `IntegrityError`, a kind of `DriftError` | Same |

After the first `DriftError`, every later call in that session fails with the same error, and it is
raised again when the session closes. An agent that catches all exceptions therefore cannot hide it.

**Byte-identical** means that every replay of a run gives your program the same bytes. While
recording, a provider may have formatted its JSON with different spacing; the *values* are the same,
except for redacted parts.

### Tools

Replay returns the recorded result and **does not run the tool**. If the tool raised an error, it is
raised again: built-in types such as `ValueError` keep their type, and others become
`RecordedToolError`. Custom classes are not imported from a data file, for safety.

Everything a tool does, including model calls and other tools it uses, belongs to that tool's own
record. None of it is recorded separately, because none of it happens on replay.

`--live-tools` runs tools for real while model answers stay recorded. **This is unsafe:** it can send
email, charge cards or delete data again. It is off by default and prints a warning. If a live result
differs from the recorded one, that is drift.

### Streaming

Stream events are stored and replayed in the same order and with the same boundaries between events.
The delays between them are not reproduced. If a stream broke or was closed early, replay ends at
the same event.

### Retries

Each attempt is its own record, so a `429` followed by a success replays as a `429` and then a success.
The SDK's own waiting time between attempts still happens.

## Diff

1. Line up the calls of both runs by kind and name, allowing for added and removed calls.
2. Classify each difference: tool-call sequence, tool arguments, tool result, text, finish reason,
   token counts, model or settings, error, and added or removed call.
3. Mark each differing step as one of:
   - **origin:** the input was the same, apart from the model name and sampling settings, but the
     output differs. Behaviour changed here.
   - **inherited:** the input was already different, so this may only be a consequence.
   - **unmatched:** only one run made this call, so there is no input to compare.

   Tool-call ids are random in every run, so they are ignored in this comparison.
4. Report the first divergence first, as readable text or JSON.

"Origin" says where the recordings part, not why. Models are random, so two recordings of the *same*
model can differ too. One pair of runs is not proof that a model is better or worse.

Estimated cost arrives in v0.2 with a price file that you provide. Built-in prices would go stale.

## Counterfactuals (v0.2)

You will be able to copy a run, change one recorded tool result, and replay the copy. The copy
records its source and what changed. This is a **simulation**. Recorded model answers were given to
the old result, so strict replay is expected to report drift at the next model call. Seeing how a
model reacts requires a live call from that point.

## Limits

- **Time, random numbers and UUIDs** are not frozen. If they reach a prompt, replay reports drift. Pass
  them in as arguments, or put them behind a `@replaydeck.tool` function.
- **Undecorated side effects** happen again on replay. Replay is not a sandbox.
- **Parallel calls** must start in a stable order. Calls started from several threads may not, and will
  then report drift.
- **Tools whose output varies** (search, clock) replay one recorded sample.
- **Redaction merges values.** Two requests that differ only in a removed secret or email look the same.
  Code that calculates something from a secret can also cause drift, because replay supplies the label.
- **Changed redaction rules** can cause drift in older runs. The manifest stores a fingerprint of the
  rules so that this can be explained.

## Alternatives considered

- **Our own chat client:** simpler inside, but users would have to rewrite their agents.
- **Replacing SDK methods at run time:** needs no code change, but breaks when an SDK changes its
  internals.
- **A local proxy:** works with any language, but is a server process, which this project excludes.
- **Looking up responses by hash in any order:** more forgiving with parallel calls, but would miss
  reordered steps, and order is exactly what an agent regression often changes.
