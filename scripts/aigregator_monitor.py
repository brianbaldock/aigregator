#!/usr/bin/env python3
"""Install as aigregator_{daily,weekly}_monitor.py only after the Actions cutover."""
import datetime as dt
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def sync(repo):
    def git(*args):
        return subprocess.check_output(['git', *args], cwd=repo, text=True, timeout=60,
                                       stderr=subprocess.DEVNULL).strip()
    if git('branch', '--show-current') != 'main' or git('status', '--porcelain'):
        raise ValueError('expected clean main')
    git('fetch', '--quiet', 'origin', 'main')
    git('merge', '--ff-only', 'origin/main')
    if git('rev-parse', 'HEAD') != git('rev-parse', 'origin/main') or git('status', '--porcelain'):
        raise ValueError('local tree does not match published source')


def verify(repo, kind, target):
    # Do not trust the verifier's zero exit code: pending also returns zero.
    result = subprocess.run([sys.executable, '-I', 'scripts/verify_run.py', '--kind', kind,
                             '--target', target, '--json', '--retries', '2', '--delay', '10'],
                            cwd=repo, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=160)
    return json.loads(result.stdout) if result.returncode == 0 else {'status': 'failed'}


def handoff(path, status, target, url, clock):
    payload = {'status':status, 'slug':target, 'url':url, 'written_at':clock.isoformat(),
               'detail':'live article and index verified' if status == 'OK' else 'not verified'}
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as stream:
        json.dump(payload,stream)
    os.replace(stream.name, path)


def check(kind, repo, path, clock):
    weekly = kind == 'weekly'
    target = clock.strftime('%G-W%V' if weekly else '%Y-%m-%d')
    section = 'weekly' if weekly else 'digests'
    url = f'https://aigregator.news/{section}/{target}.html'
    if weekly:
        handoff(path, 'FAIL', target, url, clock)
    sync(repo)
    if verify(repo,kind,target).get('status') != 'ok':
        raise ValueError('missing or pending edition')
    if weekly:
        handoff(path,'OK',target,url,clock)
    return url


if __name__ == '__main__':
    installed = {f'aigregator_{kind}_monitor.py':kind for kind in ('daily','weekly')}
    kind = installed.get(Path(__file__).name)
    if not kind:
        sys.exit('Install a named monitor first')
    try:
        link = check(kind, Path.home()/'projects/AIgregator', Path('/tmp/aig-weekly-handoff.json'),
                     dt.datetime.now(dt.timezone.utc))
    except Exception as exc:
        print(f'AIgregator {kind} FAIL ({type(exc).__name__}): check Actions and live artifacts.')
        sys.exit(1)
    print(f'AIgregator {kind} verified: {link}')
