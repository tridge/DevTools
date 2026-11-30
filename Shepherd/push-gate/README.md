# push gate

Claude Code sessions may only `git push` to (repo, remote, branch) targets you
have allowed one by one. Every other push is denied.

| File | What |
|---|---|
| `claude-push-gate` | PreToolUse hook on Bash. It allows a push only when it is a standalone command to an allow-listed target, and denies anything else that might push. |
| `git-allow-push` | manages the allow list `~/.claude/push_allow_list.jsonl` |
| `test-claude-push-gate.py` | tests the hook against a private copy with a scratch allow list and scratch repos |

## Install

    ln -s $PWD/claude-push-gate $PWD/git-allow-push ~/bin/

then add the hook to `~/.claude/settings.json`. `onFailure: block` makes a crash
in the hook deny the command rather than let it through:

```json
"hooks": {
  "PreToolUse": [
    {
      "matcher": "Bash",
      "hooks": [
        {"type": "command", "command": "/home/USER/bin/claude-push-gate",
         "timeout": 15, "onFailure": "block"}
      ]
    }
  ]
}
```

Don't also add settings deny rules for `git push`, because those would block the
allowed pushes too.

## git-allow-push

    git-allow-push                    current repo and branch, default remote
    git-allow-push -b pr-foo          pr-foo, in whichever worktree of this repo has it checked out
    git-allow-push -b pr-foo -r myfork --dir /path/to/checkout
    git-allow-push --list
    git-allow-push --remove           remove the entry for this repo, branch and remote
    git-allow-push --remove-all       remove every entry for this repo and its worktrees

The default remote is `$GIT_ALLOW_PUSH_REMOTE`, else `origin`. Set it to the
name of the remote for your GitHub fork.

An entry records the remote's push URLs. If they change later, the push is
denied until you run `git-allow-push` again. `--remove` still works after the
remote has been deleted. Updates to the list are locked, so runs at the same
time can't undo each other.

## What the hook allows

Only this form, with nothing else in the command:

    [cd DIR &&] git [-C DIR]... push [safe opts] REMOTE BRANCH... [2>&1] [| tail|head N]

On top of the form, it checks that:
- every destination is on the allow list;
- an explicit destination is written in full (`HEAD:refs/heads/pr-foo`). Git
  matches a short destination name against the remote's refs, and that match
  could be a tag;
- the remote's push URLs are unchanged since the entry was added;
- no config widens or redirects the push: `remote.*.push`, `remote.*.mirror`,
  `remote.*.receivepack`, `push.recurseSubmodules` or `submodule.recurse`
  enabling recursion, or `push.followTags` without `--no-follow-tags`. For
  settings that appear in more than one config file, it uses the value that
  takes effect.

Push aliases are found in the starting directory and in any directory the
command switches to with `cd` or `-C`. A `user:password@` in a URL is hidden in
the hook's messages; credentials in a URL's query string are not.

`onFailure: block` needs a Claude Code version that supports it. On an older
version a crashing hook would let the command through.

A command in any other shape that contains "git" and the word "push" is denied.
This includes a commit message or a file name; `git stash push` is the one
exception. To get past this:
- write commit messages with the Write tool and use `git commit -F FILE`;
- use a glob for file names, e.g. `~/bin/*-allow-p*`.

The hook guards against pushes made by mistake; it is not a sandbox. A script
written by one command and run by a later command can't be seen from here.

## Tests

    ./test-claude-push-gate.py        prints FAILURES: 0

The tests work in scratch repos with their own allow list and aliases, and never
touch the real allow list.
