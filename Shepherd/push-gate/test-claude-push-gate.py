#!/usr/bin/env python3
# tests for claude-push-gate (next to this script); runs a private copy against a scratch allow list
import json, os, subprocess, sys, tempfile

HOOK = os.path.join(os.path.dirname(os.path.realpath(__file__)), 'claude-push-gate')
d = tempfile.mkdtemp(prefix='gate-test-')  # keep "push" out of the paths in the test commands
R, B = os.path.join(d, 'repo'), os.path.join(d, 'other')
allow_file = os.path.join(d, 'allow.jsonl')
hook = os.path.join(d, 'gate')
src = open(HOOK).read().replace("os.path.expanduser('~/.claude/push_allow_list.jsonl')", repr(allow_file))
open(hook, 'w').write(src)
os.chmod(hook, 0o755)

def sh(c, cwd=R):
    subprocess.run(c, shell=True, cwd=cwd, check=True, capture_output=True)

for repo in (R, B):
    sh(f'git init -q -b master {repo}', d)
    sh('git commit -q --allow-empty -m x && git remote add fork /nonexistent && git remote add origin /nonexistent2 '
       '&& git checkout -q -b pr-foo && git tag v1', repo)
# repo-local aliases that expand to a push
sh("git config alias.pfork 'push fork master' && git config alias.preview '!git push fork HEAD'")
sh("git config alias.pother 'push origin master'", B)
with open(allow_file, 'w') as f:
    f.write(json.dumps({'dir': R, 'remote': 'fork', 'branch': 'pr-foo', 'pushurls': ['/nonexistent']}) + '\n')

def gate(cmd, cwd=R):
    inp = json.dumps({'tool_name': 'Bash', 'cwd': cwd, 'tool_input': {'command': cmd}})
    out = subprocess.run([hook], input=inp, capture_output=True, text=True)
    if out.returncode:
        return 'ERROR'
    return json.loads(out.stdout)['hookSpecificOutput']['permissionDecision'] if out.stdout.strip() else 'none'

P = 'git push fork pr-foo'
cases = [('allow', c) for c in [
    P, 'git push -f fork pr-foo', 'git push -fu fork pr-foo', 'git push --force-with-lease fork HEAD',
    'git push fork HEAD:refs/heads/pr-foo', 'git push fork +pr-foo',
    'git -C . push --force-with-lease=pr-foo:0123456789abcdef0123456789abcdef01234567 fork pr-foo', 'git push fork refs/heads/pr-foo:refs/heads/pr-foo',
    f'cd {R} && {P}', P + ' 2>&1', P + ' 2>&1 | tail -3', 'git push fork -- pr-foo', "git push 'fork' \"pr-foo\"",
    '  ' + P + '  ']] + [('deny', c) for c in [
    'git push fork', 'git push origin pr-foo', 'git push fork master', 'git push fork pr-foo master',
    'git push fork :pr-foo', 'git push fork v1:pr-foo', 'git push fork HEAD:pr-foo', 'git push fork pr-foo:pr-foo',
    f'cd {B} && git pother', f'git -C {B} pother', f'cd {d} && cd other && git pother', 'git push fork pr-foo:refs/tags/x',
    'git push --all fork', 'git push --mirror fork', 'git push --tags fork pr-foo',
    'git push --delete fork pr-foo', 'git push --recurse-submodules=on-demand fork pr-foo',
    'git push --repo=x fork pr-foo', 'git push -o x fork pr-foo', 'git push --receive-pack=x fork pr-foo',
    'git push', f'git status && {P}', f'git add -A && git commit -m x && {P}',
    'for b in pr-foo; do git push fork $b; done', 'if true; then git push origin x; fi',
    '{ git push origin x; }', '! git push origin x', '>/dev/null git push origin x',
    '/usr/lib/git-core/git-push origin x', 'git subtree push --prefix=x origin x', 'git send-pack /x master',
    'g\\it push origin x', "gi''t push origin x", "git pu''sh origin x", 'git \\\npush origin x',
    'echo `git push origin x`', 'echo "$(git push origin x)"', 'cd x # note\ngit push origin x',
    'echo "<<EOF"\ngit push origin x', 'cat <<<EOF\ngit push origin x',
    'git -c alias.p=push p origin x', 'git config alias.p push; git p origin x',
    f'export GIT_DIR=x; {P}', f'GIT_DIR=x {P}', f'PATH=/x:/usr/bin {P}', f'false && cd {R}; {P}', f'cd {R} & {P}',
    'echo git push origin x | bash', "bash -c 'git push origin x'", 'gh repo sync',
    'git config help.autocorrect immediate', 'git pfork', 'git preview', f'{P}; git push origin master']] + [
    ('none', c) for c in [
    'git status', 'git log --oneline | head -3', 'git stash push -m wip', 'ls push', 'pushd /tmp', 'echo hello',
    'docker push foo', "cat <<'EOF' > /dev/null\nhello\nEOF", 'git commit -m "fix the parser"']]

bad = 0
def check(want, got, label):
    global bad
    ok = want == got
    bad += not ok
    print(f"{'ok ' if ok else 'BAD'} want={want:5} got={got:5} {label}")

for want, c in cases:
    check(want, gate(c), repr(c)[:70])
check('deny', gate(P, cwd=B), 'allowed triple from a different repo')
check('deny', gate(P, cwd=d), 'from a non-repo dir')
check('allow', gate(f'git -C {R} push fork pr-foo', cwd=d), 'git -C from elsewhere')

# config that changes what an allowed push does
for setup, undo, label in [
        ('git config remote.fork.pushurl /evil', 'git config --unset remote.fork.pushurl', 'pushurl changed'),
        ('git config url./evil.pushInsteadOf /nonexistent', 'git config --unset url./evil.pushInsteadOf', 'pushInsteadOf'),
        ('git config remote.fork.mirror true', 'git config --unset remote.fork.mirror', 'remote mirror'),
        ('git config remote.fork.push +refs/heads/*:refs/heads/*', 'git config --unset remote.fork.push', 'remote.push refspec'),
        ('git config push.followTags true', 'git config --unset push.followTags', 'push.followTags'),
        ('git config push.recurseSubmodules on-demand', 'git config --unset push.recurseSubmodules', 'recurseSubmodules'),
        ('git config submodule.recurse true', 'git config --unset submodule.recurse', 'submodule.recurse'),
        ('git config --add remote.fork.mirror false && git config --add remote.fork.mirror true',
         'git config --unset-all remote.fork.mirror', 'mirror set twice, last true'),
        ('git config --add push.followTags false && git config --add push.followTags true',
         'git config --unset-all push.followTags', 'followTags set twice, last true')]:
    sh(setup)
    check('deny', gate(P), label)
    if label == 'push.followTags':
        check('allow', gate('git push --no-follow-tags fork pr-foo'), 'followTags with --no-follow-tags')
    sh(undo)
check('allow', gate(P), 'allowed again after config undone')
sh('git config push.recurseSubmodules no && git config submodule.recurse true')
check('deny', gate(P), 'submodule.recurse set after push.recurseSubmodules=no')
sh('git config --unset submodule.recurse && git config --unset push.recurseSubmodules')

# credentials in a changed push URL are not echoed back
sh('git config remote.fork.pushurl https://user:secret@example.com/x.git')
inp = json.dumps({'tool_name': 'Bash', 'cwd': R, 'tool_input': {'command': P}})
out = subprocess.run([hook], input=inp, capture_output=True, text=True).stdout
res = json.loads(out)['hookSpecificOutput'] if out.strip() else {}
check('deny', res.get('permissionDecision', 'none') if 'secret' not in out and '***@' in out else 'leaked',
      'push URL credentials redacted')
sh('git config --unset remote.fork.pushurl')

# bad allow-list content must not crash or allow
open(allow_file, 'a').write('not json\n{"dir": "x"}\n')
check('allow', gate(P), 'bad allow-list lines skipped')
open(allow_file, 'w').write(json.dumps({'dir': R, 'remote': 'fork', 'branch': 'pr-foo'}) + '\n')
check('deny', gate(P), 'entry without pushurls')
for raw in ['', 'null', '{"tool_name":"Bash","tool_input":null}', '{"tool_name":"Bash","tool_input":{"command":null}}']:
    out = subprocess.run([hook], input=raw, capture_output=True, text=True)
    check('none', 'ERROR' if out.returncode else ('none' if not out.stdout.strip() else 'decided'), f'odd input {raw!r}')

subprocess.run(['rm', '-rf', d])
print('FAILURES:', bad)
sys.exit(bad != 0)
