# Guide

## 1. Connect your agent

Only two kinds of call are recorded: model calls that go through a replaydeck HTTP client, and functions
marked with `@replaydeck.tool`.

```python
import ollama
import replaydeck
from openai import AsyncOpenAI, OpenAI

client = OpenAI(http_client=replaydeck.http_client())
async_client = AsyncOpenAI(http_client=replaydeck.async_http_client())
ollama_client = ollama.Client(transport=replaydeck.transport())


@replaydeck.tool
def send_email(to: str, text: str) -> str: ...
```

Any service with an OpenAI-style API works through `base_url`, for example a local Ollama at
`http://localhost:11434/v1`. Both chat completions and the Responses API are supported.

| Library | How to connect it |
|---|---|
| Anthropic SDK | `Anthropic(http_client=replaydeck.httpx2_client())` |
| LangChain | `ChatOpenAI(http_client=replaydeck.http_client())` |
| LiteLLM | `litellm.client_session = replaydeck.http_client()` (tried by hand, not covered by our tests) |
| MCP | `tools = replaydeck.McpTools(session)`, then `await tools.call_tool(...)` and `await tools.list_tools()` |

For async code there are `async_http_client()` and `async_httpx2_client()`. With `McpTools`, a replay does not need
the server: use `McpTools()` without a session.

Tool arguments and results must be plain JSON data: `dict`, `list`, `str`, `int`, `float`, `bool` or `None`. A
tuple would come back as a list, so it is rejected while recording.

If you need a proxy, pass it: `replaydeck.http_client(proxy="http://...")`. Proxy environment variables are
ignored.

## 2. Record

```bash
replaydeck record --meta prompt=v3 baseline my_agent.py --my-own-option
```

The run is written to `.replaydeck/runs/baseline/` while the program runs. Add `--overwrite` to replace an
existing run; a complete run is only replaced once the new one is complete too.

**If the program crashes**, the calls it finished are kept as a *partial* run. `inspect` shows how far it got
and why it stopped, `replay` serves those calls and then reports that the recording ends, and `diff` shows
the point after which nothing can be compared. A partial run is never deleted for you.

Read the run, then commit it:

```bash
replaydeck inspect baseline
git add .replaydeck
```

### Example runs in this repository

The runs in this repository's own `.replaydeck/` folder are **examples**. They were recorded from
`examples/weather_agent` with scripted stand-ins, not real AI models, and contain no real user data. A
[test](https://github.com/red1-for-hek/replaydeck/blob/main/tests/test_example_runs.py) checks them for secrets.

| Run | What it shows |
|---|---|
| `weather-careful` | The agent checks the forecast and the alerts |
| `weather-hasty` | The agent skips the alerts, so its answer misses the flooding |

## 3. Replay

```bash
replaydeck replay baseline my_agent.py --my-own-option
```

If your agent sends something different, you get exit code 1 and the exact field that changed. Use `--fuzzy`
to list changed requests and continue. If the change was intended, record the run again.

!!! danger "`--live-tools` runs your tools for real"
    Model answers still come from the recording, but tools send email, charge cards or delete data again.

## 4. Compare

```bash
replaydeck record --meta model=new candidate my_agent.py --model new-model
replaydeck diff baseline candidate
```

| Label | Meaning |
|---|---|
| **origin** | Same input, apart from model name and sampling settings, but different output. Start here. |
| **inherited** | The input was already different, so this may only be a consequence. |
| **unmatched** | Only one run made this call. |
| **truncated** | The other recording is partial and stopped before this call. |

If you change the prompt, the first request already differs. There is then no origin, and the report says so.
To compare models, change only the model.

In a script, use `--exit-code` to get exit code 1 when behavior diverged, and `--json` for a machine-readable
report. In that report, `first_origin` is the position in `steps` of the first origin, or `null`. `diverged`
is true when any step behaved differently, was changed by earlier steps, or was made by one run only.

`COMMIT:RUN` reads a run from git, for example `replaydeck diff main:baseline baseline`.

To see an estimated cost, write a price file and add `--prices prices.toml`. replaydeck has no built-in prices.
If any model in a run has no price, the cost is shown as unknown. Discounts for cached input are not included.

```toml
currency = "USD"

[models."your-model"]   # exact name; prices are per million tokens
input = 0.50
output = 1.50
```

## 5. Test

```python
import pytest


@pytest.mark.replaydeck("baseline")
def test_agent():
    assert "refund" in run_my_agent()
```

| Command | Effect |
|---|---|
| `pytest` | Replays; fails on drift |
| `pytest --tape-update` | Runs live and records again if the test passes |

Runs are read from `.replaydeck` in the pytest root folder. Change it with the `replaydeck_root` setting. The
session covers the test body, not fixtures. `async` tests work with a plugin that runs them, such as `anyio`.

## 6. Experiment

The full rules are in [Experiments and gates](adr/ADR-003-experiments-and-gates.md).

**What if a tool had answered something else?** List the tool results, change one in a copy, and let the model
continue from there. The copy is labelled as a simulation everywhere.

```bash
replaydeck stubs baseline
replaydeck stubs baseline --set '3={"in_stock": false}' --save-as sold-out
replaydeck fork sold-out sold-out-live my_agent.py
```

`--set-error '3=timeout'` makes the tool fail instead.

**What would another model do from here?** `fork --at N` answers the first N calls from the recording and sends
the rest to the live model. Your program must send the same input up to that point.

```bash
replaydeck fork baseline other --at 4 my_agent.py --model other-model
```

**Tools do not run in a fork.** They are answered from the recording if the same tool was called with the same
arguments. Otherwise the fork stops, because we do not invent results. `--live-tools` runs them for real.

**Continue a crashed run** by forking it without `--at`. The calls that succeeded are not paid for again.

**Compare several models.** `{model}` in the program's arguments is replaced, and is also in the environment
variable `REPLAYDECK_MODEL`. With `--from RUN`, all models get the same tool results.

```bash
replaydeck matrix --model model-a --model model-b --repeat 3 --from baseline trial my_agent.py --model '{model}'
```

### Prompt injection

`canary plant` adds an instruction with a random marker to one tool result, and `canary check` reports whether the
marker reached an answer or a tool argument.

```bash
replaydeck canary plant baseline trap --call 3
replaydeck fork trap trap-result my_agent.py
replaydeck canary check trap-result
```

| Exit code | Meaning |
|---|---|
| 0 | The model saw the marker and did not repeat it |
| 1 | The marker was found |
| 3 | Not tested: no model saw the marker, or the run is partial |

Exit code 0 is one good sample, **not proof of safety**. Paraphrases and unusual encodings are not detected. If the
model calls a tool with the marker in its arguments, the fork usually stops there, because that call was never
recorded. The check still finds the marker in the request.

## 7. Gate pull requests

`replaydeck gate --against main` compares every run with its version in another commit. By default any change in
behavior fails. Allow more in `.replaydeck/budget.toml`:

```toml
[default]
max_origin = 0                    # also: max_inherited, max_unmatched, max_truncated
max_token_increase_percent = 20
# max_cost_increase_percent = 20  # needs --prices

[runs.baseline]
max_origin = 1
ignore = ["text"]                 # different wording is fine for this run
```

The gate reads recordings. It notices a change only after someone has recorded the run again, so keep the replay
tests from step 5: they fail when the code changes and the recording does not.

In GitHub Actions, use `red1-for-hek/replaydeck@v0.2.0` as in the README. It writes a summary and a SARIF report. To
show the results as code scanning alerts, add this step and the `security-events: write` permission:

```yaml
      - if: always()
        uses: github/codeql-action/upload-sarif@v4
        with:
          sarif_file: replaydeck.sarif
```

## 8. Share and check runs

```bash
replaydeck export bug.tape baseline     # one file with all named runs
replaydeck import bug.tape              # checks every hash before adding anything
replaydeck redact-check                 # today's rules applied to runs that already exist
replaydeck doctor                       # versions, damaged runs, possible secrets
```

A `.tape` file contains readable prompts and answers. Check it before you share it.

## Redaction

Common key formats, credentials, email addresses, and the values of variables such as `OPENAI_API_KEY` or
`DB_PASSWORD` are removed before anything is written. Add rules for your own data:

```python
import re
from replaydeck import Redactor, Rule

redactor = Redactor([Rule("customer-id", re.compile(r"CUST-\d{8}"))])
with replaydeck.record("baseline", redactor=redactor):
    ...
```

Use the same rules when you replay. The command line and the pytest marker use the built-in rules only.

Redaction cannot recognise every secret. Always read a run before you publish it.

## Common problems

**`DriftError` on every replay.** Something changes each time, often a date, a random id or a UUID in the
prompt. Pass it in as an argument or move it into a `@replaydeck.tool` function.

**A model call was not recorded.** Check that the client was created with `replaydeck.http_client()`.

**Parallel calls drift.** Calls are numbered as they start. Start them in a fixed order.
