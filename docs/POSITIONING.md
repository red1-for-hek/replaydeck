# Positioning

Last checked: 2026-12-23, against each project's public README, documentation
and, where a behaviour was unclear, its source. Projects change quickly. If a
row is out of date or unfair, please open an issue and it will be corrected.

## Name check

`replaydeck` was unregistered on PyPI on that date, and is now published there. GitHub has a few unrelated
projects with the same name, for example
[SYNTAX-DCS/ReplayDeck](https://github.com/SYNTAX-DCS/ReplayDeck) (flight-simulator
replays) and an OBS Studio instant-replay plugin. They are small and in a
different field, so the name is usable, but search results will be shared.

## Comparison

| Project | Scope | Storage | Infrastructure | License |
|---|---|---|---|---|
| **replaydeck** (v0.2, alpha) | Python library and CLI: record, replay, diff, fork, gate | JSONL and a JSON manifest, meant to be committed | None | Apache-2.0 |
| [AgentTape](https://github.com/MITHRAN-BALACHANDER/AgentTape) (PyPI `agenttape` 0.1.8) | Python record/replay of LLM, tool and HTTP calls; pytest plugin; diff; HTML viewer | YAML cassettes, meant to be committed | None | MIT |
| [FlightBox](https://github.com/he-yufeng/FlightBox) (PyPI `flightbox`) | Python record, replay, diff and evidence reports for OpenAI, Anthropic and LiteLLM | SQLite file; JSONL export | None | MIT |
| [agent-flight-recorder](https://github.com/ondraulehla/agent-flight-recorder) (PyPI `flightrec` 0.1.0) | Runs Claude Code tasks N times; reports pass rate, flakiness and cost; diffs tool paths | JSONL traces | E2B sandbox account and a Claude subscription | MIT |
| [OrcaReplay](https://github.com/Continuum-AI-Corp/OrcaReplay) (npm `orcareplay`) | Records unmodified agents through a local proxy; replay, fork and model comparison | JSONL and blobs, git-ignored by default | None for replay; local proxy process while running | Apache-2.0 |
| [Tracely](https://github.com/Jwuthri/Tracely-ai) (PyPI `tracely-ai`) | Production tracing, failure clustering, regression cases, CI gate | Postgres, ClickHouse, Redis, object storage | Self-hosted stack or their cloud | MIT |
| [Langfuse](https://github.com/langfuse/langfuse) | Observability, evals, prompt management, gateway | Postgres, ClickHouse, Redis, object storage | Self-hosted stack or their cloud | MIT, except `ee/` directories |
| [promptfoo](https://github.com/promptfoo/promptfoo) | Prompt and agent evals, red teaming, CI checks | Local results and cache | None; usually live model calls | MIT |

## Where others are already strong

These ideas were on our original "wedge" list. They are **not** unique to us.

- **Plain files in git.** AgentTape already does this well, with readable YAML.
- **A written account of determinism.** AgentTape documents its replay modes and
  also freezes the clock, UUIDs and random seeds. We do not freeze those.
- **Editing a recorded tool result.** AgentTape supports hand-editing cassettes.
- **Trying another model.** OrcaReplay can fork a coding-agent run at a chosen step,
  restore the workspace, and compare several models. This is deeper than our
  `fork` and `matrix`: we do not restore files, and we need a Python agent you can change.
- **Finding the first divergence.** agent-flight-recorder aligns two tool paths and reports
  the first step where they differ.
- **A pytest plugin.** AgentTape has one.
- **CI gates and a GitHub Action.** Tracely and promptfoo have both. promptfoo also
  emits SARIF from its code scanner and uses canary values in red-team checks.
- **Recording agents you cannot modify.** OrcaReplay does this. We do not.

## What replaydeck concentrates on

1. **Separating a divergence from its consequences.** The diff marks a step as *origin* when
   the same input produced a different output, and as *inherited* when its input had already
   changed. We read the comparison code of AgentTape, FlightBox, agent-flight-recorder and
   OrcaReplay on the date above and did not find this distinction. It is the headline feature.
2. **Strict, ordered replay that cannot be missed.** Every live request is compared
   with the recorded one, in order. A mismatch is raised again when the session ends,
   so an agent's own `try/except` cannot hide it. For contrast, FlightBox's replayer
   serves responses in sequence without comparing requests (read at commit `aeeb8c6`).
3. **Labelled counterfactuals.** Editing a tool result creates a new run that names its
   source and what was edited, so a simulation is not mistaken for a recording. After an edit
   the real model continues, and tools still answer from the recording.
4. **Canaries placed into a recorded run.** Any recorded tool result can become a prompt-injection
   test. This is one simple attack. promptfoo has far more of them.
5. **A drift budget from files alone.** A CI gate and SARIF report computed from
   committed files, with no backend. It counts origins separately from consequences.

## When to choose something else

- Your agent is a closed CLI such as Claude Code: use **OrcaReplay**.
- You need frozen clocks and UUIDs, or YAML cassettes: use **AgentTape**.
- You need production monitoring, dashboards or team workflows: use **Langfuse** or
  **Tracely**.
- You need to score answer quality or red-team a system: use **promptfoo**.
- You only need to mock HTTP in tests: use
  [VCR.py](https://github.com/kevin1024/vcrpy) or
  [pytest-recording](https://github.com/kiwicom/pytest-recording).
