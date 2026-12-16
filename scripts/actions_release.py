"""Actions driver. Only trusted code chooses files, runs commands and publishes."""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib import request

import actions_editor
import publication_checks
from project_discovery import _repo_identity
import verify_run

ROOT = Path(__file__).resolve().parents[1]


def path_for(kind, day):
    if kind == 'daily':
        return Path('digests') / f'{day.isoformat()}.md'
    if kind != 'weekly' or day.weekday() != 3:
        raise ValueError('weeklies require the Thursday edition')
    return Path('weekly') / day.strftime('%G-W%V.md')


def install(incoming, dest, sha):
    if incoming.is_symlink() or not incoming.is_file() or not 0 < incoming.stat().st_size <= 500_000:
        raise ValueError('not a bounded regular file')
    data = incoming.read_bytes()
    if hashlib.sha256(data).hexdigest() != sha or not data.decode('utf-8').startswith('# '):
        raise ValueError('candidate integrity failure')
    with dest.open('xb') as out:
        out.write(data)


def confirm_live(kind, target):
    result = verify_run.evaluate(kind, target, ROOT, dt.datetime.now(dt.timezone.utc), retries=12, delay=15)
    if result['status'] != 'ok':
        raise ValueError('live surfaces did not verify')
    print(f'{target}: published bytes match the committed edition')


def run(*args, strict=False):
    # No model/service credentials or workflow file commands in validation subprocesses.
    env = {k: os.environ[k] for k in ('PATH', 'HOME', 'AIG_RUN_DIR', 'LANG', 'TMPDIR') if k in os.environ}
    if strict:
        env['AIGREGATOR_STRICT_URLS'] = '1'
    print('Running', args[0], flush=True)
    subprocess.run([sys.executable, str(ROOT/'scripts'/args[0]), *args[1:]], cwd=ROOT,
                   env=env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def evidence(items):
    # Fetch public documentation separately. Never give the model browsing capabilities.
    remaining = actions_editor.PROJECT_BUDGET
    for row in items:
        row.pop('readme_excerpt', None)
        if row.get('tier') == 'projects' and remaining:
            remaining -= 1
            identity = _repo_identity(row['url'])
            if not identity:
                continue
            url = 'https://api.github.com/repos/' + identity + '/readme'
            try:
                req = request.Request(url, headers={'Accept':'application/vnd.github.raw+json'})
                with request.urlopen(req, timeout=5) as resp:
                    row['readme_excerpt'] = resp.read(3000).decode('utf-8', 'replace').strip()
            except OSError:
                pass  # The editor must explicitly exclude candidates without documentation.
    return items


def draft(kind, day, folder):
    def ask(prompt):
        return actions_editor.ask(kind, prompt)
    if kind == 'daily':
        items = json.loads((folder / 'digest_items.json').read_bytes())
        result = actions_editor.daily(items, ask)
        (folder/'curation.json').write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
    else:
        import actions_weekly
        candidate = actions_weekly.generate(ROOT, day, ask)
        (folder/'weekly.md').write_text(candidate, encoding='utf-8')


def build(kind, source, *, full=False):
    if kind == 'weekly':
        if source.stat().st_size < 4096:
            raise ValueError('truncated roundup')
        import actions_weekly
        year, week = source.stem.split('-W')
        end = dt.date.fromisocalendar(int(year), int(week), 4)
        actions_weekly.check_written(ROOT, end, source.read_text(encoding='utf-8'))
        run('test_weekly_gate.py', '--compact')
    elif full:
        run('validate_digest.py', '--date', source.stem)
    run('build.py', strict=True)
    if kind == 'daily':
        if full:
            run('validate_digest.py', '--date', source.stem, '--docs', 'docs')
        if publication_checks.check_docs(ROOT/'docs', source, source.stem)['errors']:
            raise ValueError('rendered surfaces inconsistent')
    run('verify_seo.py')
    run('verify_run.py', '--kind', kind, '--target', source.stem, '--local')


def check_input(folder, day):
    manifest, consumed = publication_checks.check_provenance(folder, day.isoformat())
    if manifest['errors'] or manifest['counts']['successful_sources'] < 3:
        raise ValueError('incomplete gather')
    items = json.loads((folder/'digest_items.json').read_bytes())
    if publication_checks.check_lineage(folder, items, day.isoformat(), consumed=consumed)['errors']:
        raise ValueError('input lineage failed')
    (folder/'digest_items.json').write_text(json.dumps(evidence(items), ensure_ascii=False), encoding='utf-8')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('phase', choices=['preflight','inputs','draft','validate','build','live'])
    args = parser.parse_args()
    kind = os.environ['KIND']
    day = dt.date.fromisoformat(os.environ['EDITION_DAY'])
    source = ROOT / path_for(kind, day)
    if args.phase == 'live':
        confirm_live(kind, source.stem)
        return
    if day != dt.datetime.now(dt.timezone.utc).date():
        raise ValueError('date changed; refusing to backdate')
    if source.exists() or source.is_symlink():
        raise ValueError('edition already exists')
    folder = Path(os.environ['RUNNER_TEMP'])/'gather'
    os.environ['AIG_RUN_DIR'] = str(folder)
    if args.phase == 'preflight':
        folder.mkdir(mode=0o700)
        if kind == 'weekly':
            paths = [ROOT/'digests'/f'{day - dt.timedelta(days=i)}.md' for i in reversed(range(7))]
            if not all(p.is_file() for p in paths):
                raise ValueError('missing daily editions, refusing a shifted window')
            run('weekly_ledger.py', *paths)
    elif args.phase == 'inputs':
        run('merge_score.py')
        run('translate.py')
        check_input(folder, day)
    elif args.phase == 'draft':
        draft(kind, day, folder)
    elif args.phase == 'validate':
        if kind == 'daily':
            run('curate.py', '--validate')
            run('write_digest.py', '--date', day.isoformat(), '--digests-dir', str(source.parent))
        else:
            with source.open('xb') as out:
                out.write((folder/'weekly.md').read_bytes())
        build(kind, source, full=True)
        data = source.read_bytes()
        with (folder.parent/'candidate.md').open('xb') as out:
            out.write(data)
        with open(os.environ['GITHUB_OUTPUT'], 'a') as out:
            print('sha=' + hashlib.sha256(data).hexdigest(), file=out)
    elif args.phase == 'build':
        install(folder.parent/'incoming'/'candidate.md', source, os.environ['EXPECTED_SHA'])
        build(kind, source)
        with open(os.environ['GITHUB_OUTPUT'], 'a') as out:
            print('source=' + str(source.relative_to(ROOT)), file=out)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        # Logs are public. Do not echo model text, URLs, source data, or environment values.
        gate = actions_editor.public_gate(exc)
        if gate is not None:
            print(f'Edition stage rejected (ValueError; gate={gate}).', file=sys.stderr)
        else:
            print(f'Edition stage rejected ({type(exc).__name__}). See last named gate.', file=sys.stderr)
        sys.exit(1)
