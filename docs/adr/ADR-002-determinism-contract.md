# ADR-002: Determinism contract

- Status: **Accepted** on 2026-12-23
- Date: 2026-12-23
- Amended on 2026-12-23 for v0.2: added "Crash safety / partial tapes"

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
- Unsupported endpoints raise an error, so a run is never silently incomplete. v0.2 supports
  OpenAI-style `/chat/completions` and `/responses`, Anthropic `/v1/messages` and Ollama `/api/chat`.
- Tool arguments and results must be plain JSON data. A tuple, for example, would come back as a list,
  so it is rejected during recording instead of behaving differently on replay.

## Crash safety / partial tapes

A flight recorder is most useful after a crash. v0.1 kept calls in memory until the end and lost them all
if the program failed. From v0.2 a run is written **while it happens**.

### While recording

1. When recording starts, the run folder and a manifest with `"status": "partial"` are created.
2. Each call is redacted and added to `calls.jsonl` as soon as it finishes. The number of completed calls in
   the manifest is then updated.
3. When the program ends normally, the calls are put in order, the totals and `content_hash` are filled in,
   and the status becomes `"complete"`.

If the program raises an exception, is interrupted, or makes a call that cannot be recorded, the run stays
`partial`, with the reason in `stopped_by`. If the process is killed there is no chance to write a reason,
but the file and the manifest from step 2 are still there. **A partial run is never deleted for you.**

### What a partial tape contains

- Every call that finished. A call still in progress when the process was killed is lost. After an
  exception, a stream that was open is kept up to its last event and marked `closed`.
- A half-written last line is ignored. Any other damage is still an `IntegrityError`, and so is a file with
  fewer calls than the manifest counted.
- Parallel calls can finish out of order, so a crash can leave a gap. Replay and diff use the calls
  **before the first gap**. `inspect` lists the others.
- If a call could not be recorded and the program carried on, nothing after that point is kept, because the
  order would no longer be true.

### An existing recording is not lost

Recording under a name that already has a *complete* run is only possible with `overwrite`. The new recording
is then written to `NAME.partial` and replaces the old one only when it is complete. After a crash you have
both. An existing *partial* run is replaced directly when you ask to overwrite it.

### Replaying a partial tape

The completed calls replay as usual. When the program asks for more than was recorded, or ends, replay raises
`PartialRunError`, a kind of `DriftError`. It names how many calls were completed and why recording
stopped. In `fuzzy` mode, a program that ends without asking for more gets a report instead of an error. A test
can therefore never pass on half a recording without saying so. If your program fails in the same way as it
did when it was recorded, you see its own error, with a note that the run is partial.

### Comparing a partial tape

The report gives the point where the recording stopped. Calls that only the other run made after that point are
marked **truncated**, not *unmatched*: we do not know whether the stopped run would have made them.
`--exit-code` returns 1, because the runs could not be fully compared.

### What this costs

- **Secrets.** Built-in rules and secrets from environment variables are applied before the first write, as
  before. But a key with no known format, that is not in an environment variable, is only recognised when
  it is first used in a request header. If a tool returned that same key *earlier*, it is on disk until
  then. The file is rewritten as soon as the key is recognised. If the process is killed in between, it
  stays. v0.1 did not have this window. To close it, put the key in an environment variable whose name ends in
  `API_KEY`, `TOKEN`, `SECRET` or `PASSWORD`, or pass a `Redactor` that knows it.
- **Power failure.** Data is handed to the operating system after every call, so it survives a crash of the
  program. It is not forced to the physical disk, so a power failure can lose the last calls.

## Replay

The *n*-th live call is compared with the *n*-th recorded call. The live request is redacted in the
same way and then hashed.

| Situation | `strict` (default) | `fuzzy` |
|---|---|---|
| Request matches | Recorded outcome | Recorded outcome |
| Same kind and name, different content | `DriftError` | Recorded outcome, and the drift is reported |
| Different kind or tool, or an extra call | `DriftError` | `DriftError`; there is no sensible answer to give |
| Program ends before using every record | `DriftError` | Reported |
| Recording is partial, and all its calls were used | `PartialRunError`, a kind of `DriftError` | Reported at the end; `PartialRunError` if the program asks for more |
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
   - **truncated:** the other run is partial and stopped before this call.

   Tool-call ids are random in every run, so they are ignored in this comparison.
4. Report the first divergence first, as readable text or JSON.

"Origin" says where the recordings part, not why. Models are random, so two recordings of the *same*
model can differ too. One pair of runs is not proof that a model is better or worse.

Estimated cost is shown only with a price file that you provide. Built-in prices would go stale.

## Counterfactuals (v0.2)

You can copy a run, change one recorded tool result, and replay the copy. The copy records its source and what
changed. This is a **simulation**. Recorded model answers were given to the old result, so strict replay is
expected to report drift at the next model call. Seeing how a model reacts requires a live call from that point:
a *fork*. ADR-003 has the rules for both.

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
