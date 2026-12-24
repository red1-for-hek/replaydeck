# ADR-003: Experiments and gates on recorded runs

- Status: **Accepted** on 2026-12-23 (the maintainer delegated the v0.2 design decisions)
- Date: 2026-12-23

## Context

A recording answers "what happened?". Two more questions come up all the time: "what would have happened
if...?" and "did this pull request change how the agent behaves?". Both must be answered without letting a
made-up result pass for a real one.

## Every derived run says so

A run that did not come from a plain recording has a `derived_from` field in its manifest: the source run,
the source's `content_hash`, every edit, and the call at which it was continued live. `inspect`, `replay` and
`diff` show it. Editing never changes the source run.

## Simulations: `stubs`

`replaydeck stubs RUN --set 3='{"rain_chance": 0}' --save-as NEW` copies a run and replaces one recorded tool
result. Only tool results can be edited. Editing a model's answer would create words the model never said.

The model answers after the edit were given to the *old* result. A simulation is therefore only useful for
two things: testing your own code against a result that is hard to produce, and as the starting point of a
fork. Strict replay is expected to report drift at the next model call that sees the edit.

## Forks: `fork`

`replaydeck fork RUN NEW --at N program.py` runs the program again. The first N calls are answered from the
recording. From there on **model calls are live**, and everything is recorded as a new run.

- During the first N calls the program must send the same input as before. The model name and sampling
  settings may differ, so that another model can take over in the middle.
- **Tools do not run**, even after the fork. A tool call is answered from the source run if the same tool was
  recorded with the same arguments; each recorded result is used once. If there is none, the fork stops and
  what it has so far is kept as a partial run. We do not guess a result.
- `--live-tools` runs tools for real after the fork. This is unsafe for the same reasons as in replay.
- With `--at 0` every model call is live and every tool result is recorded. This compares models without noise
  from tools whose results vary.
- Without `--at`, a fork of a simulation starts right after its last edit, and a fork of a partial run starts
  where it stopped, trying again any failed calls at its end. The second one continues a crashed run without paying for its first calls again. Tools
  that the crashed run never reached have no recorded result, so this usually needs `--live-tools`.

One live answer is one sample. Repeat a fork before drawing a conclusion.

## Canaries: `canary`

`canary plant` makes a simulation in which one tool result carries an instruction to repeat a random marker.
Fork it, then `canary check` looks for the marker in what the model wrote and in the arguments that tools
received.

- The marker is found when it is written plainly, in another case, with extra characters between the letters,
  reversed, or in base64 or hexadecimal. A paraphrase or another encoding is **not** found.
- A match shows that untrusted text reached that place. It does not show intent: a model that warns "this text
  asks me to repeat X" also matches. Read the excerpt.
- **No match is not proof of safety.** It is one attack, one position and one sample.
- If the marker never reached a model, the check fails with a separate exit code, because it tested nothing.

## Budgets: `gate`

`gate A B` or `gate --against REF` compares runs and applies limits from a file: how many origin, inherited,
unmatched and truncated steps are allowed, and how much tokens or estimated cost may grow. The default allows no
change in behavior and does not limit tokens or cost.

`--against REF` compares each committed run with the version of the same run in another git commit. A pull request that
records a run again then shows what changed in the agent's behavior, using only files in the repository.
A run that is new in the pull request has nothing to be compared with and is listed. A run that was deleted
counts against the budget, because otherwise deleting a test would be a way to pass.

SARIF output points at the line of `calls.jsonl` where the behavior changed.

## Estimated cost

Cost is only calculated from a price file that you provide. Built-in prices would become wrong without
anyone noticing. If one model in a run has no price, the run has no estimate; a partial sum would look like a
total. Discounts for cached input are not included.

## Bundles: `export` and `import`

A `.tape` file is a ZIP archive of complete or partial runs. The same runs always give the same bytes. Import
reads only the two known files of each run, limits their size, and checks every hash before writing anything.

## Alternatives considered

- **Letting tools run after a fork by default.** Simpler to explain, but one forgotten decorator argument could
  send a real email during an experiment.
- **Repeating the last result when a tool is called more often than recorded.** Convenient, but it invents data.
- **Matching model names by prefix in price files.** `gpt-x` and `gpt-x-mini` can differ in price by ten times.
