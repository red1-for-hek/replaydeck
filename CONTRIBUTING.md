# Contributing

Thank you for helping. For anything larger than a small fix, please open an issue first so that we can agree
on the idea before you spend time on it.

## Set up

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then:

```bash
git clone https://github.com/red1-for-hek/replaydeck
cd replaydeck
uv sync --all-groups
```

## Check your change

```bash
uv run ruff format .
uv run ruff check .
uv run mypy
uv run pytest
uv run mkdocs build            # only if you changed the docs
```

CI runs the same checks, on Linux, macOS and Windows. Tests need no network, API key or model.

## What we look for

- Each change has a test that fails without it.
- Functions are small, and docstrings explain why something exists.
- Claims in the docs are backed by a test or an example that can be run.
- A change to the file format or the replay rules also updates the matching document in `docs/adr/`.
- No real secrets, personal data or generated files.

Use short commit messages such as `fix: keep stream order after a retry`.

## The docs site

The site is built with Material for MkDocs. Its maintainers state that it is in maintenance mode, with
critical fixes and security updates until **May 5, 2027**
([changelog](https://squidfunk.github.io/mkdocs-material/changelog/), read on 2026-12-23). They recommend
[Zensical](https://zensical.org/docs/compatibility/mkdocs/migration/), which reads the same `mkdocs.yml`. The
site needs a decision before that date. The docs are plain Markdown, so nothing is lost if it moves.

## Out of scope

A web dashboard, a hosted service, a tracing backend, an agent framework, and prompt management. See
[the roadmap](docs/roadmap.md) for what is planned.

By contributing, you agree that your work is licensed under Apache-2.0.
