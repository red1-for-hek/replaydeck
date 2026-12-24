# Security

## Report a problem

Please do not describe a vulnerability in a public issue. Use **Report a vulnerability** in the repository's
[Security tab](https://github.com/red1-for-hek/replaydeck/security). If that button is missing, open an issue
that says only that you need a private contact, without any details.

A secret that is written to disk in spite of the built-in rules is a security problem. Please report it with a
made-up secret of the same format, never a real one.

Only the latest version receives fixes.

## What to know before you publish recordings

- **Recordings contain your prompts, tool results and model answers as readable text.** Redaction works on
  patterns. It lowers the risk but cannot recognise every secret or all personal data. Read each run before
  you commit it to a public repository.
- **Keep keys in environment variables** with names that end in `API_KEY`, `TOKEN`, `SECRET` or `PASSWORD`. Their
  values are then known before anything is written. A key of an unknown format that is *not* in the environment
  is recognised only when it is first used. If a tool returned it before that, it is briefly on disk.
- **If a real secret was committed, revoke it.** Deleting the file does not remove it from git history.
- **Hashes are not signatures.** They detect accidents and casual edits. Someone who edits a run can also
  recompute its hashes.
- **`replaydeck record` and `replaydeck replay` run your program** with your permissions. Replay is not a
  sandbox: functions without `@replaydeck.tool` run normally.
- **`fork` and `matrix` call live models** and can cost money. Your program receives answers that nobody has reviewed.
- **Import only `.tape` files you trust.** Import checks names, sizes and hashes, but a bundle can contain any
  recorded answer, and replaying it feeds that answer to your program.
- **`--live-tools` runs tools using recorded model answers.** Never use it with a run you do not trust.
