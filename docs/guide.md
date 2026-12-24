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
`http://localhost:11434/v1`.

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

If you change the prompt, the first request already differs. There is then no origin, and the report says so.
To compare models, change only the model.

In a script, use `--exit-code` to get exit code 1 when behavior diverged, and `--json` for a machine-readable
report. In that report, `first_origin` is the position in `steps` of the first origin, or `null`. `diverged`
is true when any step behaved differently, was changed by earlier steps, or was made by one run only.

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
