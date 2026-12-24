# replaydeck

[![CI](https://github.com/red1-for-hek/replaydeck/actions/workflows/ci.yml/badge.svg)](https://github.com/red1-for-hek/replaydeck/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](https://github.com/red1-for-hek/replaydeck/blob/main/LICENSE)

**Record an LLM or agent run into plain files, replay it offline, and see where a new model or prompt
first changed its behavior.**

You swap the model behind your agent and the final answer gets worse. Which step went wrong, and which
later differences only followed from it? replaydeck compares two recorded runs and separates the two:

```text
$ replaydeck diff weather-careful weather-hasty
Behavior diverged at step 2: same input, different output.
After it: 0 step(s) with changed input, 2 call(s) made by only one run.

step 2  model call  [ORIGIN - same input, different output]
    tool_sequence: ["get_alerts"] -> (no tool call)
    text: "" -> "Yes. Rain is likely."

step 3  tool get_alerts  [unmatched - only one run made this call]
    removed {"city":"Dhaka"}
```

*(Shortened. The two "models" in this example are fixed scripts, so you get the same result.)*

- **Plain files in git.** A run is one JSONL file and one JSON manifest. No server, database or account.
- **Offline replay.** Model answers and tool results come from the recording. Tools do not run.
- **Strict by default.** A changed request is an error, even if your agent catches all exceptions.
- **Secrets removed before writing.** Known key formats, emails and credentials are replaced with labels.
- **Crash-safe.** If the program dies, the calls it finished are still there.
- **Experiments and a CI gate.** Change a tool result, continue with another model, test for prompt injection,
  and fail a pull request whose recorded behavior changed too much.

> **Status: alpha (v0.2).** The file format can still change. It is tested with the real `openai`, `anthropic`,
> `ollama`, `langchain-openai` and `mcp` Python packages against simulated servers, not against live services.

## Try it in five minutes

You need [git](https://git-scm.com) and [uv](https://docs.astral.sh/uv/getting-started/installation/).
You do not need an API key or a model download.

```bash
git clone https://github.com/red1-for-hek/replaydeck
cd replaydeck
uv sync
```

**1. Replay a run that is already in this repository.** The tools print `[tool]` when they really run.
Here they stay silent:

```bash
uv run replaydeck replay weather-careful examples/weather_agent/agent.py
```

**2. Record your own run**, with a different scripted model:

```bash
uv run replaydeck record my-run examples/weather_agent/agent.py --model scripted-brief
```

**3. Compare them:**

```bash
uv run replaydeck diff weather-careful my-run
```

**4. See drift detection.** Ask about another city, and replay stops at the first changed request:

```bash
uv run replaydeck replay weather-careful examples/weather_agent/agent.py --city Sylhet
```

To use a real local model, start [Ollama](https://ollama.com) and pass its name, for example
`--model llama3.2`.

## Use it in your project

You need Python 3.12 or newer.

```bash
uv add replaydeck    # or: pip install replaydeck
```

Change two things in your agent:

```python
import replaydeck
from openai import OpenAI

client = OpenAI(http_client=replaydeck.http_client())  # 1. pass our HTTP client


@replaydeck.tool  # 2. mark functions that touch the outside world
def search_orders(customer_id: str) -> list[dict]: ...
```

Outside a recording or replay, both behave normally. The
[guide](https://github.com/red1-for-hek/replaydeck/blob/main/docs/guide.md#1-connect-your-agent) shows the same
for Anthropic, Ollama, LangChain and MCP tools.

Then record and replay from the command line as above, or in Python:

```python
with replaydeck.record("baseline"):
    run_my_agent()

with replaydeck.replay("baseline"):
    run_my_agent()  # no network, no tools
```

### As a regression test

```python
@pytest.mark.replaydeck("baseline")
def test_agent_checks_the_order_first():
    assert "refund" in run_my_agent()
```

`pytest` replays the run. `pytest --tape-update` runs it live and records it again. A failing test never
replaces a recording.

### As a gate on pull requests

```yaml
on: pull_request
permissions:
  contents: read
jobs:
  drift:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7.0.1
        with:
          fetch-depth: 2
      - uses: red1-for-hek/replaydeck@v0.2.0
```

It compares the recorded runs in the pull request with those in the target branch, using only the files in git.
No model is called and no key is needed.

### Test for prompt injection

This plants an instruction in the weather forecast. One scripted model obeys it and leaks the marker:

```bash
uv run replaydeck canary plant weather-careful trap --call 1
uv run replaydeck fork trap trap-result examples/weather_agent/agent.py --model scripted-gullible
uv run replaydeck canary check trap-result
```

### Commands

| Command | What it does |
|---|---|
| `replaydeck record RUN program.py ...` | Run a Python program and save its calls |
| `replaydeck replay RUN program.py ...` | Run it again with recorded answers; exit code 1 on drift |
| `replaydeck diff A B [--json] [--exit-code]` | Show where two runs diverged |
| `replaydeck inspect [RUN] [--json]` | List runs, or check and show one |
| `replaydeck stubs RUN --set 3=JSON --save-as NEW` | Copy a run with a different tool result, labelled as a simulation |
| `replaydeck fork RUN NEW --at N program.py ...` | Repeat the first N calls, then continue with a live model |
| `replaydeck canary plant` / `check` | Test whether a model obeys text hidden in a tool result |
| `replaydeck matrix --model A --model B NAME program.py ...` | Record several models, several times, and compare |
| `replaydeck gate --against COMMIT` | Fail if recorded behavior changed more than your budget allows |
| `replaydeck export` / `import` | Move runs as one `.tape` file |
| `replaydeck redact-check`, `replaydeck doctor` | Look for secrets and damaged runs |

Put replaydeck's own options before the run name. Everything after the program belongs to the program.

## What it does and does not promise

Replay returns the **recorded outputs for the recorded inputs, in order**. It does not ask the model again
and says nothing about what the model would answer today.

- **A diff shows where, not why.** Models are random, so two recordings of the *same* model can differ. One
  pair of runs does not prove that a model is better.
- **Prompts and answers are stored as readable text.** Redaction works on patterns and cannot recognise every
  secret. Read a recording before you publish it.
- **Clocks, random numbers and UUIDs are not frozen.** If one reaches a prompt, replay reports drift.
- **`--live-tools` is unsafe.** It repeats real side effects, such as sending email.
- **One experiment is one sample.** Repeat a fork or a matrix. A canary that was not repeated does not prove that an
  agent is safe.
- Only OpenAI-style `/chat/completions` and `/responses`, Anthropic `/v1/messages` and Ollama `/api/chat` calls
  through a Python `httpx` or `httpx2` client are supported. Other model calls raise an error while recording instead of being skipped.

The [determinism contract](https://github.com/red1-for-hek/replaydeck/blob/main/docs/adr/ADR-002-determinism-contract.md)
has the full rules, including streaming, retries and parallel calls.

## Is this the right tool?

Several good projects overlap with this one. For frozen clocks or YAML recordings use AgentTape. For agents
you cannot modify, such as Claude Code, use OrcaReplay. For production monitoring use Langfuse or Tracely, and
for scoring answer quality use promptfoo. The
[comparison](https://github.com/red1-for-hek/replaydeck/blob/main/docs/POSITIONING.md) lists what each does
better.

## More

- [Guide](https://github.com/red1-for-hek/replaydeck/blob/main/docs/guide.md): streaming, redaction rules, the JSON report
- [Benchmark notebook](https://github.com/red1-for-hek/replaydeck/blob/main/benchmarks/divergence.ipynb): checks that the diff finds known differences
- [Roadmap](https://github.com/red1-for-hek/replaydeck/blob/main/docs/roadmap.md)
- [Contributing](https://github.com/red1-for-hek/replaydeck/blob/main/CONTRIBUTING.md) and [security](https://github.com/red1-for-hek/replaydeck/blob/main/SECURITY.md)

Licensed under Apache-2.0.
