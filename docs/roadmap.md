# Roadmap

Only v0.1 exists. Everything below it is a plan and can change.

## v0.1 (current)

- Record, replay and diff for OpenAI-style chat completions and Ollama chat
- `record`, `replay`, `diff` and `inspect` commands, and a pytest plugin
- Redaction before writing, and integrity checks

## v0.2

- Canary markers: put a marker in untrusted tool output and report where it later appears
- Counterfactual runs: change one recorded tool result, clearly labelled as a simulation
- `matrix`: record one task with several models
- Export bundles for sharing a run
- GitHub Action with a drift budget and a SARIF report
- Estimated cost in the diff, using a price file you provide

## v0.3 and later

- Anthropic provider
- LiteLLM, LangChain and MCP adapters
- A migration policy for the file format
- Speed target: 10,000 events in under 5 seconds

## Not planned

A web dashboard, a hosted service, a tracing backend, an agent framework, or a prompt manager.
