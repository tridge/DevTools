# /codex

A Claude Code slash command that runs the **OpenAI Codex CLI** non-interactively
on a task, then has Claude summarise and review Codex's output — a quick way to
get a second opinion from a different model and flag where the two disagree.
Context is **retained across calls** so successive `/codex` invocations form one
ongoing conversation.

## Install

From this directory:

```sh
ln -s $PWD/codex.md ~/.claude/commands/codex.md        # gives you /codex in Claude Code
ln -s $PWD/../../Shepherd/codex-session ~/bin/          # the threading wrapper
```

Requires the `codex` CLI on `$PATH`. First use needs a one-time `codex login` in
your own terminal (Codex auth is interactive; the command can't do it for you).

## Usage

```
/codex check foo.py for off-by-one errors in the ring buffer
/codex is this commit message accurate for the diff?
/codex --new start a fresh thread, forgetting prior context
```

The command passes the arguments to `codex-session` on stdin, using a quoted
heredoc so they arrive verbatim, with no `$`, backtick or brace expansion.
`codex-session` keeps one Codex conversation per working directory, so each
`/codex` call in the same directory continues the previous one. It prints
`>> [codex] resuming session <id>` (or `starting new session`) first, so you can
see which it did. See [`../../Shepherd/README.md`](../../Shepherd/README.md#codex-session)
for how the threading works.

Start over with `--new` (e.g. `/codex --new ...`); `/codex --new` alone just resets
the current directory's thread.

The heredoc ends at a line consisting of just `CODEX_PROMPT_EOF`, so a prompt
can't contain that line.

After Codex finishes, Claude summarises what it inspected and concluded, surfaces
anything actionable (file:line citations, suggested edits), explicitly flags any
disagreement with Claude's own earlier assertions, and waits for you to decide —
it does not auto-apply changes. Codex runs agentically, so bigger tasks take a
while.
