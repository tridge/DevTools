---
name: shepherd
description: Shepherd one of the user's draft AIReview PRs to done — clean local Claude review, clean local Codex review, AP-Review ACCEPT on the PR, and green CI, all at the same head — fixing and pushing in a loop that re-checks every 30 minutes. Use when the user runs /shepherd NNNN, /shepherd status, /shepherd resume|stop|coder NNNN, or when the loop's own "/shepherd tick" fires.
---

# /shepherd — take a draft PR to "ready"

The goal for each PR is that **one head commit** has all four of:

1. **claude** — a clean local Claude review (fresh subagent, no prior context)
2. **codex** — a clean local Codex review (fresh Codex thread)
3. **apreview** — `Verdict: ACCEPT` from the AP-Review bot, reviewed at that head
4. **ci** — every check green

Any new commit makes all four stale, so fix in batches and push as rarely as possible.

The helper `~/.claude/skills/shepherd/shepherd.py` (call it `H` below) owns the state,
which is in `~/.claude/shepherd/$CLAUDE_CODE_SESSION_ID.json`. Use it for every fact it
can give you, rather than re-deriving facts by hand. It prints JSON for everything except
`status`.

## Dispatch on `$ARGUMENTS`

| argument | action |
|---|---|
| `NNNN`, `owner/repo#NNNN` or a PR URL (`https://github.com/ArduPilot/ardupilot/pull/34131`, any repo; the URL is the unambiguous form for multi-repo work) | **start**: see below. In `resume`/`stop`, a bare number, `owner/repo#NNNN` or the URL's `owner/repo#NNNN` all work. |
| `help` | show the user the command list from this table and the four goals, briefly. Do nothing else. |
| `status` (or nothing) | run `H status` and show its table verbatim. Add one line per blocked PR repeating its question. Do nothing else. |
| `status all` | run `H status --all`, which shows every live Claude session's shepherded PRs, read-only, with a branch column. It also lists every open draft AIReview PR of the user's that no live session is driving, as `candidate` rows, with live AP-Review and CI status and what is needed before shepherd can start (usually a git-allow-push entry). Show the table verbatim and add the blocked questions. Pass `--stale` to include sessions that have exited, and `--done` to include finished or stopped PRs. Do nothing else; never act on another session's PR. |
| `tick` | **tick**: the loop body, below. This is what the cron job sends. |
| `resume NNNN [answer…]` | apply the user's answer, run `H set NNNN active`, make sure the loop exists, then run a tick for that PR now |
| `stop NNNN` | `H set NNNN stopped --note "stopped by user"`. If no active PRs remain, delete the cron job. |
| `coder NNNN [claude\|codex]` | show, or set, which LLM writes the fixes for that PR (`H coder NNNN [who]`). Setting it by hand turns off the automatic switch for that PR. |

## Start

1. Run `H add SPEC`. If it exits 2 (`refused`), **stop**. Tell the user each reason verbatim.
   - The helper refuses PRs that are not drafts, PRs without the `AIReview` label, and PRs
     with no git-allow-push entry for the PR branch.
   - If the allow-list entry is missing, give the exact command for the user to run in the
     checkout: `git-allow-push --dir <checkout> --branch <branch> --remote <remote whose
     push URL is github.com:<head owner>/<repo>>`. Find the checkout with
     `git worktree list` and the remote with `git remote -v`, but do not add the entry
     yourself, and do not edit `~/.claude/push_allow_list.jsonl`.
   - The helper also refuses a PR that another live Claude session is already shepherding.
     Tell the user which session has it. Never edit or delete another session's state file
     in `~/.claude/shepherd/`.
   - Never work around a refusal. For example, do not convert the PR to a draft or add the
     label yourself.
2. Ensure the loop exists:
   - Run `H cron`. If the stored id is not in `CronList`, create the job with `CronCreate`
     (cron `"7,37 * * * *"`, prompt `"/shepherd tick"`, recurring) and store it with
     `H cron <id>`.
   - One job serves every PR in the session.
   - Recurring jobs expire after 7 days. Whenever a tick sees a job older than 6 days
     (`epoch` in `H cron`), delete it and create a new one.
3. Run a tick for this PR straight away, then report what you did and the next check time.

## Tick

For each PR whose state is `active`, run `H snapshot KEY`. Then work through the steps
below in order.

### 1. Gate

- If `pr.errors` is non-empty, run `H set KEY stopped --note "<errors>"`, tell the user why,
  and move on to the next PR.
  - This catches a PR that has been closed, has been marked ready for review, or has lost
    its `AIReview` label. The user may have done any of these on purpose.
- If `pr.local.dirty` is true, or `pr.local.relation` is `behind N`, `diverged` or
  `unknown`, **ask** (see Questions).
  - The user may be editing in that checkout, or may have pushed from elsewhere.
  - Never stash, reset, rebase or check out over that work.
  - The one exception is `unknown`: run `git -C DIR fetch REMOTE BRANCH` first and take a
    new snapshot.
- `pr.local.relation` of `rewritten (ours, unpushed)` is fine. It means our own rebase or
  autosquash has not been pushed yet, so carry on with step 2.
- If `pr.mergeable` is `CONFLICTING`, rebase now (step 4a) even if there is nothing else to
  fix. If the rebase stops on a conflict, abort it and **ask**. Conflict resolution is the
  user's call.

### 2. Local reviews at the local head

Let `LH` be `pr.local.local_head`.

For each of `claude` and `codex` in turn: if `goals.<kind>` is not `pass`, or its review was
made at a different head than `LH`, run that review on the range `BASE..LH`.

Both reviews always run, whichever LLM is the coder (step 3). The coder's own clean review
is required as well as the other's.

- To get `BASE`, take the merge-base of `LH` with the upstream base branch. Run a fetch of
  `pr.base` from the remote that points at `pr.repo` first. Only fetch; never change the
  base checkout.
- **claude**: start a *fresh* `Agent` (general-purpose).
  - Give it only these: the checkout dir, the commit range, the PR title and the review
    instructions below.
  - Never give it earlier findings, your fixes, or your opinion. Anchoring defeats the
    point of a clean review.
- **codex**: run this as its own Bash call, with `--new` as a separate word before the
  single-quoted prompt:
  `cd DIR && CODEX_THREAD=shepherd-NNNN-review codex-session --new '<the same review instructions, with the range>' </dev/null`
  - The named thread keeps the review from replacing the user's own `/codex` thread in
    that directory.
  - Run it in the background, and pick up the result when it finishes.
  - Your standing `/codex` rule is to wait for you before applying anything. That rule does
    not apply here, because starting `/shepherd` authorised the fixes.
- **Review instructions** for both reviewers:
  - Review commits `BASE..LH` of the repo in `DIR` for correctness bugs, regressions,
    missing edge cases, and violations of the project's conventions. For ArduPilot, those
    include one commit per subsystem, parameter names of at most 16 characters, concise
    comments, and no needless zero-initialisation of new/malloc memory.
  - Do not modify files.
  - Report each finding as `file:line`, severity (High/Medium/Low), a one-line description,
    and whether it is actionable. End with exactly `VERDICT: CLEAN` or `VERDICT: ISSUES`.
  - Put any scratch clones under `SCRATCH` (see the rules at the end), never in `/tmp`, and
    never make partial clones.
- The **coder** (`rec.coder` in the snapshot, `claude` by default) judges every finding.
  When the coder is codex, step 3 hands it the findings and it fixes or dismisses each
  one; you still check its dismissals against the rules below.
  - **Fix** the real ones.
  - **Dismiss** a false positive only with a concrete reason that you can point to in the
    code.
  - **Ask** instead of dismissing when a High-severity correctness finding seems wrong to
    you, or when the reviewers disagree on design.
- The review **passes** if it reports nothing actionable, or if every actionable finding
  was dismissed with a reason. Record the result with:
  `H record KEY <kind> pass|fail --head LH --note "<n fixed, n dismissed: why>"`

### 3. Fix

**Who writes the fix.** `rec.coder` is the coder, `claude` or `codex`. The helper switches it
from claude to codex automatically after 4 fix rounds; `H bump` reports `"switched": true`
when that happens. Changing which LLM writes the code usually breaks a deadlock in which one
LLM keeps fixing and the other keeps finding new problems.

- **coder = claude**: you make the edits yourself.
- **coder = codex**: Codex makes the edits, and you do everything around them.
  - Collect every actionable finding of this round: both local reviews, AP-Review, and the
    relevant CI log tail. Give each one its `file:line` and the reviewer's text,
    unfiltered and without your opinion of it.
  - Write the prompt to a file with the Write tool, e.g. `SCRATCH/shepherd-NNNN-fix.txt`,
    and run Codex as its own background Bash call reading it on stdin:

        cd DIR && CODEX_THREAD=shepherd-NNNN-fix codex-session --new < SCRATCH/shepherd-NNNN-fix.txt

    The prompt says "git" and "push", so the push gate denies it inline in the command,
    heredocs included. Delete the file once the round is done.

  - The prompt says:
    - you are fixing review findings on branch BRANCH, commits `BASE..LH`, of the repo in
      DIR, followed by the findings;
    - for each finding, either make the smallest correct fix by editing the working tree,
      or dismiss it with a concrete reason that points at the code;
    - follow the repo's conventions and keep comments concise; never reference local paths;
    - you may build and run tests;
    - do **not** run any git command that changes refs, the index or history (no commit,
      add, rebase, reset, checkout, stash or push);
    - end with one line per finding, `FIXED file:line …` or `DISMISSED file:line: reason`.
  - Then read `git -C DIR status` and `git -C DIR diff`.
    - Check that only files relevant to the findings changed.
    - Check each `DISMISSED` against the rules in step 2. A dismissed High finding, or a
      design disagreement, means **ask**.
    - Do not rewrite Codex's code. If the diff is broken, or the build or tests fail, send
      the failure back to the same Codex thread once:
      `cd DIR && CODEX_THREAD=shepherd-NNNN-fix codex-session < FILE`, without `--new`, with
      the prompt in a file as above. If it fails again, **ask**.
    - If the result is unusable, revert only the files in Codex's diff with
      `git -C DIR checkout -- FILE...`, never `.`. The tree was clean when Codex started, but
      the user may have edited other files while it ran.
  - You then build, test and commit the changes under the conventions below. Split them
    into per-subsystem commits and fixups as needed.

In both cases:

- Make the smallest change that fixes the finding, in the checkout's PR branch.
- Follow the repo's commit conventions:
  - For ArduPilot, put each subsystem in its own commit, prefixed `Subsystem: ...`.
  - Prefer `--fixup` plus autosquash into the commit that introduced the bug when the
    history is meant to be clean.
  - Never add AI/Claude attribution trailers or session links.
- Commit messages that mention the word "push" must go through `git commit -F FILE`, with
  the file written by the Write tool. Otherwise the push gate denies the command.
- Build or test the change with the narrowest thing that exercises it before you commit:
  - for ardupilot, a `./waf` build of an affected board or SITL, plus the relevant
    autotest when behaviour changed;
  - for Python repos, their test suite or a flake8 run on the touched files.
- Never use `--uds` for SITL.
- After each batch of fixes, run `H bump KEY`.
  - If it returns `"ask": true`, **ask**: the PR is not converging. That happens after 8
    rounds, or 4 rounds after a late switch, so Codex always gets 4 rounds as coder.
  - If it returns `"switched": true`, say so in the end-of-tick message. The next fix round
    uses Codex.
  - Also **ask** if the same finding comes back after it was fixed, unless the coder has
    not yet switched. In that case run `H coder KEY codex` and let Codex try it.
- Rebase (step 4a), then go back to step 2. Repeat at most 3 review→fix cycles in one
  tick, then let the next tick continue.

### 4a. Rebase before every update

Every push is rebased first onto the latest base branch: `origin/master` or `origin/main`,
whichever is `pr.base`. Use the remote that points at `pr.repo`. That is usually `origin`;
check with `git remote -v` rather than assuming it.

- Do this once your fixes are committed and before the local reviews of step 2. That way
  the reviews, and the build, run on the commit that will actually be pushed.
- Commands:
  - `git -C DIR fetch <upstream> <base>`
  - then `git -C DIR rebase --autosquash <upstream>/<base>`. Add `--autosquash` only when
    there are fixup commits.
- On a conflict, run `git rebase --abort`, then **ask**.
- After a rebase that moved anything, run `H rewritten KEY $(git -C DIR rev-parse HEAD)`.
  The gate then knows the divergence from the PR head is ours. Rebuild before reviewing:
  a rebase can break the build even when there are no conflicts.
- If the branch is already on top of `<upstream>/<base>`, there is nothing to do.
- Never push only to rebase. A rebase resets all four goals, so rebase only as part of an
  update that is going out anyway. The one exception is a `CONFLICTING` PR.

### 4. Push

When both local reviews have passed at `LH`, and `relation` is `ahead N` or
`rewritten (ours, unpushed)`, push as a standalone Bash command with nothing else in it.

- After a rebase, which is almost every time, force with a lease pinned to the PR head
  from this tick's snapshot (`pr.head`, full sha):

      git -C DIR push --force-with-lease=BRANCH:PRHEAD REMOTE BRANCH

  A bare `--force-with-lease` checks the remote-tracking ref, which a background fetch
  may have moved on, so it could overwrite a push that arrived after the snapshot.

- Only if the rebase moved nothing and there are only new commits, a plain
  `git -C DIR push REMOTE BRANCH` will do.
- The `push.default` setting does not matter, because the command names the remote and
  branch explicitly.
- If the claude-push-gate hook denies the push, **ask**: give the user the hook's message
  and the git-allow-push command. Never try another form of push.
- After a push, AP-Review re-reviews on its hourly sweep, and CI restarts. Both goals now
  show `waiting`/`pending`, which is expected. Stop this PR's tick here.

### 5. CI (only when the PR head equals `LH`)

- `ci.overall == "fail"`:
  - Read the failing logs with `gh run view <run-id> --log-failed`. Get the run id from the
    check's `detailsUrl`. Read only the tail that matters.
  - **Caused by the PR**: fix it (step 3).
  - **Clearly infrastructure or flaky**, such as a runner lost, a network fetch failure, or
    a timeout in an unrelated test: re-run the failed jobs once per head with
    `gh run rerun <id> --failed`, and log it in the record with
    `H set KEY active --note "rerun ..."`.
  - **The second time on the same head, or unsure**: **ask**.
- `pending`: nothing to do this tick.

### 6. AP-Review (only when the PR head equals `LH`)

- `goals.apreview` is `waiting`: nothing to do. The bot sweeps hourly.
- `fail (COMMENT|REQUEST CHANGES)` at the current head:
  - Read `apreview.body`. The full report link is in it if you need more detail.
  - Judge each finding as in step 2. Fix the real ones, batched with any CI fixes, so that
    one push serves both.
  - If you would dismiss a finding, **ask**. A dismissal leaves the bot's verdict
    unchanged, so the loop cannot finish without the user, who may want to reply on the
    PR.
  - Never post, edit or resolve PR comments or reviews yourself.

### 7. Done

When `goals.all_pass` is true:

- run `H set KEY done --note "all four goals at <head>"`;
- tell the user the PR is ready for them to mark ready-for-review. Never change the
  draft state yourself;
- use `PushNotification` if it is available.

### End of tick

- If no PR is `active` any more, delete the cron job and run `H cron none`.
- End with **one short message**.
  - When nothing changed, a single line is enough, e.g.
    `shepherd: 1805 waiting on AP-Review (pushed 488171d, CI green)`.
  - Otherwise, list what was fixed and pushed, and give any questions.

## Questions — stop and ask

Ask when something comes up that only the user can answer: a judgment call, a disagreement
with a reviewer, a design change, a rebase with conflicts, a denied push, unknown local
changes, repeated CI flakiness, or no convergence.

1. Run `H set KEY blocked --question "<the question, self-contained, with file:line or PR
   links>"`. This stops the loop **for that PR only**; others continue.
2. Put the question prominently in the final message of the tick. Use `PushNotification`
   if it is available, since the user may be away.
3. Never guess an answer to keep the loop moving.

The user answers with `/shepherd resume NNNN <answer>`.

## Rules that always apply

- **Draft PRs with the AIReview label only.** The helper enforces this at start and on every
  tick.
- **Pushes** must be standalone commands to an allow-listed target. Never touch
  `~/.claude/push_allow_list.jsonl`.
- **Never do these outward-facing actions:**
  - post PR comments or reviews;
  - edit the PR title or description;
  - change labels or draft state;
  - request reviewers;
  - merge.
  The only GitHub-side actions allowed are the push in step 4 and the one CI re-run in
  step 5.
- **Bulk data:** never put bulk working data under `/tmp`, which may be RAM. Use `SCRATCH`:
  the directory in `$SHEPHERD_SCRATCH` if it is set, else `~/.cache/shepherd`. Create it if
  needed, and remove what you put there afterwards.
- **What may appear in commits:** never reference local directory layouts in commits or
  code.
