#!/usr/bin/env python3
'''
State and status helper for the /shepherd skill.

State lives in ~/.claude/shepherd/<session id>.json so it survives compaction but is
private to one Claude session. Every subcommand prints JSON except `status`.

  shepherd.py resolve SPEC         PR facts + where to work + why it can't be shepherded
  shepherd.py add SPEC             resolve, refuse on errors, start tracking
  shepherd.py snapshot KEY         everything a tick needs for one tracked PR
  shepherd.py status [--all]       markdown table of tracked PRs (this session, or every live one)
  shepherd.py record KEY claude|codex pass|fail --head SHA [--note TEXT]
  shepherd.py set KEY STATE [--question TEXT] [--note TEXT]
  shepherd.py bump KEY             count one more fix round, print the total
  shepherd.py rewritten KEY SHA    after our own rebase/autosquash: SHA is ours, not user work
  shepherd.py cron [ID]            show / store the loop's cron job id
  shepherd.py list                 tracked PRs as JSON
  shepherd.py remove KEY

SPEC is NNNN, owner/repo#NNNN or a PR URL. KEY is owner/repo#NNNN or a bare number
when it is unambiguous among tracked PRs.
'''

import argparse
import fcntl
import glob
import json
import os
import re
import subprocess
import sys
import time

SESSION = os.environ.get('CLAUDE_CODE_SESSION_ID')
STATE_DIR = os.path.expanduser('~/.claude/shepherd')
STATE_FILE = os.path.join(STATE_DIR, f'{SESSION}.json')
LOCK_FILE = os.path.join(STATE_DIR, '.lock')
ALLOW_FILE = os.environ.get('SHEPHERD_ALLOW_FILE') or os.path.expanduser('~/.claude/push_allow_list.jsonl')
LABEL = 'AIReview'
BOT = 'AP-Review'
AI_MARKER = 'AI-generated'
VERDICT_LINE = re.compile(r'^\s*\**\s*Verdict\s*:\s*\**\s*(ACCEPT|APPROVE|COMMENT|REQUEST[\s_]+CHANGES)[\s*.]*$', re.I)
REVIEWED_AT = re.compile(r'Reviewed at head `([0-9a-f]{7,40})`')
STATES = ('active', 'blocked', 'done', 'stopped')
CODERS = ('claude', 'codex')
SWITCH_ROUNDS = 4   # fix rounds before the coder switches from claude to codex
LIMIT_ROUNDS = 8    # ask after this many, or SWITCH_ROUNDS after a late switch


def die(msg):
    print(json.dumps({'error': msg}))
    sys.exit(1)


def run(*cmd, cwd=None):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def git(d, *args):
    return run('git', '-C', d, *args)


def gh_json(*args):
    out = run('gh', *args)
    return json.loads(out) if out else None


def now():
    return time.strftime('%Y-%m-%d %H:%M')


# ---- state ----

def need_session():
    # without it every caller would share one state file and look like the same owner
    if not SESSION:
        die('CLAUDE_CODE_SESSION_ID is not set; run this from a Claude Code session')


def lock():
    '''exclusive lock across sessions, held until exit'''
    os.makedirs(STATE_DIR, exist_ok=True)
    f = open(LOCK_FILE, 'w')
    fcntl.flock(f, fcntl.LOCK_EX)
    return f


def load():
    need_session()
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except FileNotFoundError:
        return {'session': SESSION, 'cron': None, 'prs': {}}


def save(st):
    need_session()
    os.makedirs(STATE_DIR, exist_ok=True)
    st['pid'] = int(os.environ.get('CLAUDE_PID') or 0) or None
    st['label'] = os.environ.get('CLAUDE_BUFFER_NAME') or st.get('label')
    tmp = STATE_FILE + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(st, f, indent=1)
    os.replace(tmp, STATE_FILE)


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except (OSError, TypeError):
        return False


def transcript(sid):
    t = glob.glob(os.path.expanduser(f'~/.claude/projects/*/{sid}.jsonl'))
    return t[0] if t else None


def session_live(sid, st):
    if st.get('pid'):
        return alive(st['pid'])
    # state written before pids were recorded: a transcript touched recently means live
    t = transcript(sid)
    return bool(t) and time.time() - os.path.getmtime(t) < 2 * 3600


def session_label(sid, st):
    lab = st.get('label') or ''
    m = re.fullmatch(r'\*claude:(.*?)/?:(\w+)\*', lab)
    if m:
        return m.group(1) if m.group(2) == 'default' else f'{m.group(1)} ({m.group(2)})'
    if lab:
        return lab
    t = transcript(sid)
    if not t:
        return sid[:8]
    try:
        with open(t) as f:
            for _, line in zip(range(50), f):
                cwd = json.loads(line).get('cwd')
                if cwd:
                    return cwd.replace(os.path.expanduser('~'), '~', 1)
    except (OSError, ValueError):
        pass
    return os.path.basename(os.path.dirname(t))


def all_sessions():
    '''(session id, state) for every state file, this session first'''
    out = []
    for name in sorted(os.listdir(STATE_DIR)) if os.path.isdir(STATE_DIR) else []:
        if not name.endswith('.json'):
            continue
        try:
            with open(os.path.join(STATE_DIR, name)) as f:
                out.append((name[:-5], json.load(f)))
        except (OSError, ValueError):
            continue
    return sorted(out, key=lambda x: x[0] != SESSION)


def other_shepherds(key):
    '''live Claude sessions other than this one that are shepherding key'''
    out = []
    for sid, other in all_sessions():
        # case-insensitive: claims saved before keys were canonical may differ in case
        rec = next((r for k, r in other.get('prs', {}).items() if k.lower() == key.lower()), None)
        if sid == SESSION or not rec or rec.get('state') not in ('active', 'blocked'):
            continue
        if session_live(sid, other):
            out.append(f'{sid} ({session_label(sid, other)}, {rec["state"]})')
    return out


def find_key(st, key):
    m = re.search(r'github\.com/([^/]+/[^/]+)/pull/(\d+)', key)
    if m:
        key = f'{m.group(1)}#{m.group(2)}'
    m = [k for k in st['prs'] if k.lower() == key.lower()]
    if len(m) == 1:
        return m[0]
    m = [k for k in st['prs'] if k.endswith(f'#{key.lstrip("#")}')]
    if len(m) == 1:
        return m[0]
    die(f'{key} matches {len(m)} tracked PRs: {m}' if m else f'{key} is not being shepherded in this session')


# ---- PR facts ----

def parse_spec(spec):
    m = re.search(r'github\.com/([^/]+/[^/]+)/pull/(\d+)', spec) or re.fullmatch(r'([^/#\s]+/[^/#\s]+)#(\d+)', spec)
    if m:
        return m.group(1), int(m.group(2))
    if not re.fullmatch(r'#?\d+', spec):
        die(f'cannot parse PR spec {spec!r}; use NNNN, owner/repo#NNNN or a PR URL')
    n = int(spec.lstrip('#'))
    hits = gh_json('search', 'prs', '--author', '@me', '--state', 'open', '--json', 'number,repository',
                   '--limit', '200') or []
    repos = sorted({h['repository']['nameWithOwner'] for h in hits if h['number'] == n})
    if len(repos) == 1:
        return repos[0], n
    if repos:
        die(f'#{n} is an open PR of yours in several repos {repos}; use owner/repo#{n}')
    die(f'#{n} is not an open PR authored by you; use owner/repo#{n} to be explicit')


PR_FIELDS = ('number,title,url,state,isDraft,labels,headRefName,headRefOid,headRepository,'
             'headRepositoryOwner,baseRefName,author,statusCheckRollup,comments,mergeable')


def pr_view(repo, n):
    d = gh_json('pr', 'view', str(n), '-R', repo, '--json', PR_FIELDS)
    if not d:
        die(f'gh pr view {n} -R {repo} failed')
    return d


def apreview(pr):
    '''newest AP-Review comment that states a verdict, with the head it reviewed'''
    for c in reversed(pr.get('comments') or []):
        body = c.get('body') or ''
        if (c.get('author') or {}).get('login') != BOT or AI_MARKER not in body:
            continue
        if body.lstrip().startswith('> **Deprecated'):
            continue
        verdict = None
        for line in body.split('\n')[:5]:
            m = VERDICT_LINE.match(line)
            if m:
                w = re.sub(r'[\s_]+', ' ', m.group(1).upper())
                verdict = 'ACCEPT' if w in ('ACCEPT', 'APPROVE') else w
                break
        if not verdict:
            continue
        m = REVIEWED_AT.search(body)
        return {'verdict': verdict, 'reviewed_head': m.group(1) if m else None,
                'at': c.get('createdAt'), 'url': c.get('url'), 'body': body}
    return None


def ci(pr):
    ok, pending, failed = [], [], []
    for c in pr.get('statusCheckRollup') or []:
        name = c.get('name') or c.get('context') or '?'
        if c.get('__typename') == 'StatusContext' or 'state' in c and c.get('state'):
            s = (c.get('state') or '').upper()
            if s == 'SUCCESS':
                ok.append(name)
            elif s in ('PENDING', 'EXPECTED'):
                pending.append(name)
            else:
                failed.append({'name': name, 'conclusion': s, 'url': c.get('targetUrl')})
            continue
        if (c.get('status') or '').upper() != 'COMPLETED':
            pending.append(name)
        elif (c.get('conclusion') or '').upper() in ('SUCCESS', 'SKIPPED', 'NEUTRAL'):
            ok.append(name)
        else:
            failed.append({'name': name, 'conclusion': c.get('conclusion'), 'url': c.get('detailsUrl')})
    if failed:
        overall = 'fail'
    elif pending:
        overall = 'pending'
    else:
        overall = 'pass' if ok else 'none'
    return {'overall': overall, 'ok': len(ok), 'pending': pending, 'failed': failed}


def allow_entries():
    out = []
    try:
        for line in open(ALLOW_FILE):
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    except FileNotFoundError:
        pass
    return out


def url_repo(url):
    m = re.search(r'github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$', url or '')
    return m.group(1).lower() if m else None


def head_repo_of(pr):
    '''owner/name of the PR's head repo, or None if it has been deleted'''
    owner, repo = pr.get('headRepositoryOwner'), pr.get('headRepository')
    return f"{owner['login']}/{repo['name']}" if owner and repo else None


def locate(pr):
    '''the allow-listed checkout for this PR's head branch, or why there isn't one'''
    branch = pr['headRefName']
    head_repo = (head_repo_of(pr) or '').lower()
    if not head_repo:
        return None, 'the head repository of this PR has been deleted'
    cands = [e for e in allow_entries() if e.get('branch') == branch and e.get('pushurls')]
    good = [e for e in cands if any(url_repo(u) == head_repo for u in e['pushurls'])]
    if not good:
        why = (f'no git-allow-push entry for branch {branch}' if not cands else
               f'git-allow-push entries for {branch} push to {[e["pushurls"] for e in cands]}, not {head_repo}')
        return None, why
    if len(good) > 1:
        return None, f'several allow-listed checkouts for {branch}: {[e["dir"] for e in good]}'
    return good[0], None


def local_state(e, pr):
    d, b, head = e['dir'], pr['headRefName'], pr['headRefOid']
    local = git(d, 'rev-parse', '-q', '--verify', f'refs/heads/{b}')
    cur = git(d, 'symbolic-ref', '--short', '-q', 'HEAD')
    # untracked files are ignored (build trees); a failed status counts as dirty
    st = git(d, 'status', '--porcelain', '-uno')
    dirty = st is None or bool(st)
    if local is None:
        rel = 'no-branch'
    elif local == head:
        rel = 'in-sync'
    elif git(d, 'cat-file', '-e', head + '^{commit}') is None:
        rel = 'unknown (PR head not fetched)'
    elif git(d, 'merge-base', '--is-ancestor', head, local) is not None:
        rel = f'ahead {git(d, "rev-list", "--count", f"{head}..{local}")}'
    elif git(d, 'merge-base', '--is-ancestor', local, head) is not None:
        rel = f'behind {git(d, "rev-list", "--count", f"{local}..{head}")}'
    else:
        rel = 'diverged'
    return {'dir': d, 'remote': e['remote'], 'branch': b, 'checked_out': cur == b,
            'local_head': local, 'relation': rel, 'dirty': dirty}


def resolve(spec):
    repo, n = parse_spec(spec)
    pr = pr_view(repo, n)
    # GitHub's spelling, so the same PR always gets the same key
    m = re.search(r'github\.com/([^/]+/[^/]+)/pull/', pr.get('url') or '')
    if m:
        repo = m.group(1)
    errors = []
    if pr['state'] != 'OPEN':
        errors.append(f'PR is {pr["state"]}')
    if not pr['isDraft']:
        errors.append('PR is not a draft (shepherd only works on draft PRs)')
    labels = [l['name'] for l in pr.get('labels') or []]
    if LABEL not in labels:
        errors.append(f'PR does not have the {LABEL} label')
    e, why = locate(pr)
    loc = None
    if why and not head_repo_of(pr):
        errors.append(why)
    elif why:
        errors.append(why + '. In the checkout, on the PR branch, run: git-allow-push --remote <remote> '
                      f'--branch {pr["headRefName"]}')
    else:
        loc = local_state(e, pr)
        if not loc['checked_out']:
            errors.append(f'{loc["dir"]} does not have {loc["branch"]} checked out')
    return {'key': f'{repo}#{n}', 'repo': repo, 'number': n, 'title': pr['title'], 'url': pr['url'],
            'draft': pr['isDraft'], 'labels': labels, 'head': pr['headRefOid'], 'base': pr['baseRefName'],
            'head_repo': head_repo_of(pr),
            'mergeable': pr.get('mergeable'), 'local': loc, 'errors': errors}, pr


# ---- goals ----

def goals(rec, info, pr):
    head = info['head']
    def local(kind):
        r = (rec.get('reviews') or {}).get(kind)
        if not r:
            return 'todo'
        if not head.startswith(r['head']):
            return f'stale ({r["result"]} at {r["head"][:10]})'
        return r['result']
    ap = apreview(pr)
    if not ap:
        apg = 'waiting (no review yet)'
    elif not ap['reviewed_head'] or not head.startswith(ap['reviewed_head']):
        apg = f'waiting ({ap["verdict"]} at {(ap["reviewed_head"] or "?")[:10]})'
    else:
        apg = 'pass' if ap['verdict'] == 'ACCEPT' else f'fail ({ap["verdict"]})'
    c = ci(pr)
    g = {'claude': local('claude'), 'codex': local('codex'), 'apreview': apg, 'ci': c['overall']}
    g['all_pass'] = all(v == 'pass' for v in g.values())
    g['merge'] = {'MERGEABLE': 'ok', 'CONFLICTING': 'CONFLICT'}.get(pr.get('mergeable'), 'unknown')
    return g, ap, c


def ours(rec, info):
    '''a divergence caused by our own unpushed rebase/autosquash is not the user's work'''
    loc, exp = info.get('local'), rec.get('rewritten')
    # if the PR head moved since our rewrite, someone else pushed: not ours to overwrite
    # (a rewrite recorded before rewritten_from existed has no baseline, so it counts as moved)
    moved = rec.get('rewritten_from') != info['head']
    if loc and loc['relation'] == 'in-sync':
        rec.pop('rewritten', None)
        rec.pop('rewritten_from', None)
    elif loc and exp and not moved and loc['relation'] == 'diverged' and loc['local_head'] and (
            loc['local_head'] == exp or git(loc['dir'], 'merge-base', '--is-ancestor', exp, loc['local_head']) is not None):
        loc['relation'] = 'rewritten (ours, unpushed)'


# ---- commands ----

def cmd_resolve(a):
    info, _ = resolve(a.spec)
    print(json.dumps(info, indent=1))


def cmd_add(a):
    need_session()
    info, _ = resolve(a.spec)
    _lock = lock()  # so two sessions can't both claim the PR
    others = other_shepherds(info['key'])
    if others:
        info['errors'].append(f'already being shepherded by another live Claude session: {others}')
    if info['errors']:
        print(json.dumps({'refused': info['errors'], 'key': info['key']}, indent=1))
        sys.exit(2)
    st = load()
    rec = st['prs'].get(info['key'], {})
    rec.update({'repo': info['repo'], 'number': info['number'], 'title': info['title'], 'url': info['url'],
                'dir': info['local']['dir'], 'remote': info['local']['remote'],
                'branch': info['local']['branch'], 'state': 'active', 'question': None})
    rec.setdefault('started', now())
    rec.setdefault('reviews', {})
    rec.setdefault('rounds', 0)
    rec.setdefault('coder', 'claude')
    rec.setdefault('log', []).append(f'{now()} started at {info["head"][:10]}')
    st['prs'][info['key']] = rec
    save(st)
    print(json.dumps({'added': info['key'], 'dir': rec['dir'], 'remote': rec['remote'],
                      'branch': rec['branch'], 'head': info['head']}, indent=1))


def cmd_snapshot(a):
    st = load()
    key = find_key(st, a.key)
    rec = st['prs'][key]
    info, pr = resolve(key)
    ours(rec, info)
    g, ap, c = goals(rec, info, pr)
    rec['last_check'] = now()
    rec['last_goals'] = g
    rec['last_head'] = info['head']
    save(st)
    print(json.dumps({'key': key, 'record': rec, 'pr': info, 'goals': g, 'apreview': ap, 'ci': c}, indent=1))


def pr_row(key, rec, cached, notes, tag=''):
    g, head = rec.get('last_goals') or {}, rec.get('last_head') or ''
    if not cached and rec['state'] in ('active', 'blocked', 'candidate'):
        try:
            info, pr = resolve(key)
            ours(rec, info)
            g, _, _ = goals(rec, info, pr)
            head = info['head']
            if rec['state'] == 'candidate':
                rec['branch'] = pr['headRefName']
            if info['errors']:
                pre = 'cannot start yet' if rec['state'] == 'candidate' else ''
                notes.append(f'{tag}{key}: {pre + ": " if pre else ""}' + '; '.join(info['errors']))
            if info['local'] and info['local']['relation'] != 'in-sync':
                notes.append(f'{tag}{key}: local branch {info["local"]["relation"]}'
                             + (' (dirty)' if info['local']['dirty'] else ''))
        except SystemExit:
            notes.append(f'{tag}{key}: live lookup failed, showing last check')
    if rec.get('question'):
        notes.append(f'{tag}{key} QUESTION: {rec["question"]}')
    elif rec.get('log'):
        notes.append(f'{tag}{key} last: {rec["log"][-1]}')
    return (f'[{key}]({rec["url"]}) | {rec["state"]} | {head[:10]} | {g.get("claude", "?")} | '
            f'{g.get("codex", "?")} | {g.get("apreview", "?")} | {g.get("ci", "?")} | {g.get("merge", "?")} | '
            f'{rec.get("rounds", 0)} {rec.get("coder", "claude")} | '
            f'{rec.get("last_check", "-")} |')


COLS = 'PR | state | head | claude | codex | AP-Review | CI | merge | rounds | last check |'


def cmd_status(a):
    if a.all:
        return status_all(a)
    st = load()
    if not st['prs']:
        print(f'No PRs are being shepherded in this session ({SESSION}). '
              'Use `/shepherd status all` for every session.')
        return
    print(f'Loop cron job: {st.get("cron") or "none"}\n')
    print('| ' + COLS)
    print('|---' * COLS.count('|') + '|')
    notes = []
    for key, rec in st['prs'].items():
        print('| ' + pr_row(key, rec, a.cached, notes))
    if notes:
        print()
        for n in notes:
            print('- ' + n)


def status_all(a):
    rows, notes, hidden = [], [], 0
    for sid, st in all_sessions():
        prs = st.get('prs') or {}
        if not prs:
            continue
        live = session_live(sid, st)
        current = [k for k, r in prs.items() if r['state'] in ('active', 'blocked')]
        if not live and not a.stale:
            hidden += len(current)
            continue
        if not current and not a.done:
            continue
        flags = ', '.join(f for f in ('this session' if sid == SESSION else '',
                                     'loop' if st.get('cron') else 'no loop',
                                     '' if live else 'DEAD') if f)
        for key, rec in prs.items():
            if rec['state'] in ('active', 'blocked') or a.done:
                lab = rec.get('branch') or session_label(sid, st)
                if rec['state'] == 'active' and not st.get('cron') and live:
                    notes.append(f'[{lab}] {key}: WARNING active but its session has no loop job, so '
                                 'nothing will re-check it; run /shepherd resume in that session')
                rows.append(f'| {lab} [{flags}] | ' + pr_row(key, rec, a.cached or not live, notes, f'[{lab}] '))
    # every open draft AIReview PR of mine that no live session is driving
    shown = {r.split('](', 1)[0].split('[')[-1] for r in rows}
    cands = []
    if not a.cached:
        cands = gh_json('search', 'prs', '--author', '@me', '--state', 'open', '--draft', '--label', LABEL,
                        '--json', 'number,repository,url', '--limit', '100')
        if cands is None:
            notes.append('GitHub search for unshepherded draft PRs failed; candidates not shown')
            cands = []
    for c in sorted(cands, key=lambda c: (c['repository']['nameWithOwner'], c['number'])):
        key = f"{c['repository']['nameWithOwner']}#{c['number']}"
        if key in shown:
            continue
        rec = {'state': 'candidate', 'url': c['url']}
        row = pr_row(key, rec, a.cached, notes, '')
        branch = rec.get('branch') or '?'
        notes[:] = [n if not n.startswith(key) else f'[{branch}] {n}' for n in notes]
        rows.append(f'| {branch} [not shepherded] | ' + row)
    if not rows:
        print('No PRs are being shepherded' + ('.' if a.cached else
              ', and no open draft PRs of yours have the AIReview label.'))
    else:
        print('| branch | ' + COLS)
        print('|---' * (COLS.count('|') + 1) + '|')
        print('\n'.join(rows))
    if notes:
        print()
        for n in notes:
            print('- ' + n)
    if hidden:
        print(f'\n({hidden} active/blocked PR(s) in sessions that are no longer running; --stale to show)')


def cmd_record(a):
    st = load()
    key = find_key(st, a.key)
    rec = st['prs'][key]
    rec.setdefault('reviews', {})[a.kind] = {'head': a.head, 'result': a.result, 'at': now(), 'note': a.note}
    rec.setdefault('log', []).append(f'{now()} {a.kind} review {a.result} at {a.head[:10]}'
                                     + (f': {a.note}' if a.note else ''))
    save(st)
    print(json.dumps({'key': key, 'reviews': rec['reviews']}, indent=1))


def cmd_set(a):
    st = load()
    key = find_key(st, a.key)
    rec = st['prs'][key]
    rec['state'] = a.state
    rec['question'] = a.question if a.state == 'blocked' else None
    rec.setdefault('log', []).append(f'{now()} -> {a.state}' + (f': {a.note or a.question}' if (a.note or a.question) else ''))
    save(st)
    print(json.dumps({'key': key, 'state': a.state,
                      'active_left': [k for k, r in st['prs'].items() if r['state'] == 'active']}, indent=1))


def cmd_bump(a):
    st = load()
    key = find_key(st, a.key)
    rec = st['prs'][key]
    rec['rounds'] = rec.get('rounds', 0) + 1
    rec.setdefault('coder', 'claude')
    switched = rec['rounds'] >= SWITCH_ROUNDS and rec['coder'] == 'claude' and not rec.get('coder_fixed')
    if switched:
        rec['coder'] = 'codex'
        rec['switched_at'] = rec['rounds']
        rec.setdefault('log', []).append(f'{now()} {rec["rounds"]} rounds: coder switched to codex')
    save(st)
    limit = max(LIMIT_ROUNDS, rec.get('switched_at', 0) + SWITCH_ROUNDS)
    print(json.dumps({'key': key, 'rounds': rec['rounds'], 'coder': rec['coder'], 'switched': switched,
                      'ask': rec['rounds'] >= limit}))


def cmd_coder(a):
    '''show or set who writes the fixes; setting it by hand stops the automatic switch'''
    st = load()
    key = find_key(st, a.key)
    rec = st['prs'][key]
    if a.who:
        if a.who == 'codex' and rec.get('coder', 'claude') != 'codex':
            rec['switched_at'] = rec.get('rounds', 0)
        rec['coder'] = a.who
        rec['coder_fixed'] = True
        rec.setdefault('log', []).append(f'{now()} coder set to {a.who}')
        save(st)
    print(json.dumps({'key': key, 'coder': rec.get('coder', 'claude'), 'rounds': rec.get('rounds', 0)}))


def cmd_rewritten(a):
    st = load()
    key = find_key(st, a.key)
    st['prs'][key]['rewritten'] = a.sha
    # the PR head when we rewrote; snapshot runs at the start of every tick
    st['prs'][key]['rewritten_from'] = st['prs'][key].get('last_head')
    st['prs'][key].setdefault('log', []).append(f'{now()} rewrote local branch to {a.sha[:10]} (unpushed)')
    save(st)
    print(json.dumps({'key': key, 'rewritten': a.sha}))


def cmd_cron(a):
    st = load()
    if a.id is not None:
        st['cron'] = None if a.id in ('', 'none') else {'id': a.id, 'created': now(), 'epoch': int(time.time())}
        save(st)
    print(json.dumps({'cron': st.get('cron'),
                      'active': [k for k, r in st['prs'].items() if r['state'] == 'active']}))


def cmd_list(a):
    print(json.dumps(load(), indent=1))


def cmd_remove(a):
    st = load()
    key = find_key(st, a.key)
    del st['prs'][key]
    save(st)
    print(json.dumps({'removed': key}))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd', required=True)
    for name in ('resolve', 'add'):
        sub.add_parser(name).add_argument('spec')
    sub.add_parser('snapshot').add_argument('key')
    p = sub.add_parser('status')
    p.add_argument('--cached', action='store_true', help='no live GitHub lookups')
    p.add_argument('--all', action='store_true', help='every live Claude session, not just this one')
    p.add_argument('--stale', action='store_true', help='with --all: include sessions no longer running')
    p.add_argument('--done', action='store_true', help='with --all: include done/stopped PRs')
    p = sub.add_parser('record')
    p.add_argument('key')
    p.add_argument('kind', choices=('claude', 'codex'))
    p.add_argument('result', choices=('pass', 'fail'))
    p.add_argument('--head', required=True)
    p.add_argument('--note')
    p = sub.add_parser('set')
    p.add_argument('key')
    p.add_argument('state', choices=STATES)
    p.add_argument('--question')
    p.add_argument('--note')
    sub.add_parser('bump').add_argument('key')
    p = sub.add_parser('coder')
    p.add_argument('key')
    p.add_argument('who', nargs='?', choices=CODERS)
    p = sub.add_parser('rewritten')
    p.add_argument('key')
    p.add_argument('sha')
    sub.add_parser('cron').add_argument('id', nargs='?')
    sub.add_parser('list')
    sub.add_parser('remove').add_argument('key')
    a = ap.parse_args()
    globals()['cmd_' + a.cmd](a)


if __name__ == '__main__':
    main()
