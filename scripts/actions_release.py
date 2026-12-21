"""Actions driver. Only trusted code chooses files, runs commands and publishes."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib import request

import actions_editor
import edition_gates
import publication_checks
from project_discovery import _repo_identity
import source_funnel
import verify_run

ROOT = Path(__file__).resolve().parents[1]


def edition_end(kind, run_day, event):
    """Only a manual weekly can select a window ending before the pinned UTC day."""
    if kind == 'weekly' and event == 'workflow_dispatch':
        return run_day - dt.timedelta(days=(run_day.weekday() - 3) % 7)
    return run_day


def path_for(kind, day):
    if kind == 'daily':
        return Path('digests') / f'{day.isoformat()}.md'
    if kind != 'weekly' or day.weekday() != 3:
        raise ValueError('weeklies require the Thursday edition')
    return Path('weekly') / day.strftime('%G-W%V.md')


def install(incoming, dest, sha):
    if incoming.is_symlink() or not incoming.is_file() or not 0 < incoming.stat().st_size <= 500_000:
        raise GateError('candidate-file')
    data = incoming.read_bytes()
    if hashlib.sha256(data).hexdigest() != sha or not data.decode('utf-8').startswith('# '):
        raise GateError('candidate-integrity')
    with dest.open('xb') as out:
        out.write(data)


def confirm_live(kind, target):
    with checking('live-verification'):
        result = verify_run.evaluate(kind, target, ROOT, dt.datetime.now(dt.timezone.utc), retries=12, delay=15)
        if result['status'] != 'ok':
            raise GateError('live-pending' if result['status'] == 'pending' else 'live-verification')
    print(f'{target}: published bytes match the committed edition')


_STAGES = {
    'weekly_ledger.py': 'weekly-ledger', 'merge_score.py': 'merge', 'translate.py': 'translate',
    'curate.py': 'curate', 'write_digest.py': 'write-digest', 'test_weekly_gate.py': 'weekly-gate',
    'validate_digest.py': 'source', 'build.py': 'build', 'verify_seo.py': 'seo',
    'verify_run.py': 'verify-local',
}
_REASONS = {
    'curate': edition_gates.Curate, 'write-digest': edition_gates.Writer,
    'source': edition_gates.Digest, 'rendered': edition_gates.Digest,
    'build': edition_gates.Build, 'seo': edition_gates.SEO,
}
_KNOWN = set(_STAGES.values()) | set(_REASONS) | {
    'candidate-file', 'candidate-integrity', 'candidate-output', 'source-output', 'surfaces',
    'weekly-size', 'weekly-provenance', 'weekly-write', 'live-pending', 'live-verification',
}


class GateError(ValueError):
    """Only a known stage and its own exit codes can affect the public label."""

    def __init__(self, stage, status=None):
        self.gate = stage if type(stage) is str and stage in _KNOWN else 'unknown'
        if status is not None and self.gate in _REASONS:
            try:
                reason = _REASONS[self.gate](status)
            except ValueError:
                pass  # Signal, crash or unrecognized exit: report just the stage.
            else:
                self.gate += '-' + reason.name.lower().replace('_', '-')
        super().__init__(self.gate)


@contextmanager
def checking(stage):
    """Label in-process failures without forwarding their messages or tracebacks."""
    try:
        yield
    except GateError:
        raise
    except Exception:
        raise GateError(stage) from None


def link_failure_report(path, limit=8, *, categories=('access', 'dead', 'live'),
                        prefix='Rejected link hosts: '):
    """Hosts only, re-validated here, so a build names the sites behind its link verdicts."""
    try:
        lines = Path(path).read_text(encoding='ascii').splitlines()
    except (OSError, UnicodeError):
        return None
    seen = []
    for entry in lines:
        parts = entry.split(' ')
        if (len(parts) == 2 and parts[0] in categories and
                re.fullmatch(r'[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?', parts[1]) and entry not in seen):
            seen.append(entry)
    if not seen:
        return None
    shown = sorted(seen)[:limit]
    more = f' (+{len(seen) - len(shown)} more)' if len(seen) > len(shown) else ''
    return prefix + ', '.join(shown) + more


def run(*args, strict=False):
    # No model/service credentials or workflow file commands in validation subprocesses.
    env = {k: os.environ[k] for k in ('PATH', 'HOME', 'AIG_RUN_DIR', 'LANG', 'TMPDIR') if k in os.environ}
    env['AIGREGATOR_GATE_CODES'] = '1'
    if strict:
        env['AIGREGATOR_STRICT_URLS'] = '1'
    stage = _STAGES[args[0]]
    if stage == 'source' and '--docs' in args:
        stage = 'rendered'
    failures = None
    if stage == 'build' and os.environ.get('RUNNER_TEMP'):
        failures = Path(os.environ['RUNNER_TEMP']) / 'link-failures.txt'
        failures.unlink(missing_ok=True)
        env['AIGREGATOR_LINK_FAILURES'] = str(failures)
    print('Running', args[0], flush=True)
    try:
        subprocess.run([sys.executable, str(ROOT/'scripts'/args[0]), *args[1:]], cwd=ROOT,
                       env=env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except subprocess.CalledProcessError as exc:
        report = failures and link_failure_report(failures)
        if report:
            print(report, flush=True)
        raise GateError(stage, exc.returncode) from None
    except OSError:
        raise GateError(stage) from None
    walled = failures and link_failure_report(failures, categories=('walled',),
                                              prefix='Link hosts that refused the checker (passed): ')
    if walled:
        print(walled, flush=True)


def funnel(lines):
    # Diagnostics only. A logging fault must never block or alter an edition.
    try:
        for entry in lines():
            print(entry, flush=True)
    except Exception:
        print('Source funnel unavailable.', flush=True)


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
        with checking('weekly-provenance'):
            if source.stat().st_size < 4096:
                raise GateError('weekly-size')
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
        with checking('surfaces'):
            if publication_checks.check_docs(ROOT/'docs', source, source.stem)['errors']:
                raise GateError('surfaces')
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
    # The workflow passes the same UTC run date to every job, including live
    # verification after midnight. Never choose a new week from the wall clock.
    run_day = dt.date.fromisoformat(os.environ['EDITION_DAY'])
    day = edition_end(kind, run_day, os.environ.get('GITHUB_EVENT_NAME'))
    source = ROOT / path_for(kind, day)
    if args.phase == 'live':
        confirm_live(kind, source.stem)
        return
    if run_day != dt.datetime.now(dt.timezone.utc).date():
        raise ValueError('date changed; refusing to backdate')
    if source.exists() or source.is_symlink():
        raise ValueError('edition already exists')
    if kind == 'weekly':
        page = ROOT / 'docs' / 'weekly' / f'{source.stem}.html'
        if page.exists() or page.is_symlink():
            raise ValueError('weekly page already exists')
    folder = Path(os.environ['RUNNER_TEMP'])/'gather'
    os.environ['AIG_RUN_DIR'] = str(folder)
    if args.phase == 'preflight':
        folder.mkdir(mode=0o700)
        if kind == 'weekly':
            paths = [ROOT/'digests'/f'{day - dt.timedelta(days=i)}.md' for i in reversed(range(7))]
            if not all(p.is_file() and not p.is_symlink() for p in paths):
                raise ValueError('missing daily editions, refusing a shifted window')
            run('weekly_ledger.py', *paths)
    elif args.phase == 'inputs':
        run('merge_score.py')
        run('translate.py')
        check_input(folder, day)
        funnel(lambda: source_funnel.candidates_lines(folder))
    elif args.phase == 'draft':
        draft(kind, day, folder)
    elif args.phase == 'validate':
        if kind == 'daily':
            run('curate.py', '--validate')
            run('write_digest.py', '--date', day.isoformat(), '--digests-dir', str(source.parent))
            funnel(lambda: source_funnel.selection_lines(folder, source))
        else:
            with checking('weekly-write'), source.open('xb') as out:
                out.write((folder/'weekly.md').read_bytes())
        build(kind, source, full=True)
        with checking('candidate-output'):
            data = source.read_bytes()
            with (folder.parent/'candidate.md').open('xb') as out:
                out.write(data)
            with open(os.environ['GITHUB_OUTPUT'], 'a') as out:
                print('sha=' + hashlib.sha256(data).hexdigest(), file=out)
    elif args.phase == 'build':
        with checking('candidate-file'):
            install(folder.parent/'incoming'/'candidate.md', source, os.environ['EXPECTED_SHA'])
        build(kind, source)
        with checking('source-output'), open(os.environ['GITHUB_OUTPUT'], 'a') as out:
            print('source=' + str(source.relative_to(ROOT)), file=out)


if __name__ == '__main__':
    try:
        main()
    except GateError as exc:
        print(f'Edition stage rejected (gate={exc.gate}).', file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        # Logs are public. Do not echo model text, URLs, source data, or environment values.
        gate = actions_editor.public_gate(exc)
        if gate is not None:
            print(f'Edition stage rejected (ValueError; gate={gate}).', file=sys.stderr)
        else:
            print(f'Edition stage rejected ({type(exc).__name__}). See last named gate.', file=sys.stderr)
        sys.exit(1)
