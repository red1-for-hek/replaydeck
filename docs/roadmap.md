# Roadmap

Plans can change. The [changelog](https://github.com/red1-for-hek/replaydeck/blob/main/CHANGELOG.md) lists what is
finished.

## v0.2 (current)

Crash-safe recording, simulations and forks, canaries, `matrix`, a drift gate with a GitHub Action and SARIF,
estimated cost, `.tape` bundles, `redact-check`, `doctor`, and support for Anthropic, the OpenAI Responses API and
MCP tools.

## Next

- Speed target: record 10,000 calls in under 5 seconds. Version 0.2 took 5.1 to 5.5 seconds on a small two-core machine
  (`benchmarks/speed.py`); replay and diff took about 1 second or less.
- Tests against live services, starting with a local Ollama
- An automatic test for LiteLLM
- Your own redaction rules on the command line

## Not planned

A web dashboard, a hosted service, a tracing backend, an agent framework, or a prompt manager.
