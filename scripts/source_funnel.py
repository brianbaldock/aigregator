"""Public-safe source funnel counts for edition logs.

Actions logs are public. This prints integers keyed by fixed labels that live in
this file, never URLs, titles or other feed text, so a missing outlet can be
traced through gather, merge, editorial selection and rendering.
"""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

WATCHED = (
    ('reuters', 'reuters.com'), ('ap', 'apnews.com'), ('bloomberg', 'bloomberg.com'),
    ('wsj', 'wsj.com'), ('ft', 'ft.com'), ('reddit', 'reddit.com'), ('bsky', 'bsky.app'),
    ('arxiv', 'arxiv.org'), ('github', 'github.com'), ('huggingface', 'huggingface.co'),
)
LABELS = tuple(name for name, _ in WATCHED) + ('other',)
# Output names of scripts/fetchers/kagi.py QUERIES. Files outside this set are ignored.
KAGI_LANES = ('reuters', 'apnews', 'bloomberg', 'wsj', 'labs', 'funding', 'oss', 'policy')
LINK = re.compile(r'\]\((https?://[^)\s]+)\)')


def label(url):
    try:
        host = (urlsplit(url).hostname or '').lower()
    except ValueError:
        return 'other'
    for name, dom in WATCHED:
        if host == dom or host.endswith('.' + dom):
            return name
    return 'other'


def tally(urls):
    counts = Counter(label(u) for u in set(urls) if isinstance(u, str))
    return {name: counts.get(name, 0) for name in LABELS}


def line(stage, counts):
    return f'Source funnel {stage}: ' + ' '.join(f'{k}={int(counts.get(k, 0))}' for k in LABELS)


def cluster_urls(rows):
    """Each candidate's canonical URL plus every cluster member it cites."""
    for row in rows:
        if not isinstance(row, dict):
            continue
        yield row.get('url')
        for cite in row.get('source_urls') or []:
            if isinstance(cite, dict):
                yield cite.get('url')


def kagi_line(folder):
    counts = {}
    for lane in KAGI_LANES:
        try:
            data = json.loads((Path(folder) / 'kagi' / f'{lane}.json').read_bytes())
            results = data.get('data', {}).get('search', [])
            counts[lane] = len(results) if isinstance(results, list) else 0
        except (OSError, ValueError, AttributeError):
            counts[lane] = 0
    return 'Kagi lanes: ' + ' '.join(f'{k}={counts[k]}' for k in KAGI_LANES)


def candidates_lines(folder):
    rows = json.loads((Path(folder) / 'digest_items.json').read_bytes())
    return [kagi_line(folder), line('candidates', tally(cluster_urls(rows)))]


def selection_lines(folder, digest):
    rows = json.loads((Path(folder) / 'digest_items.json').read_bytes())
    chosen = json.loads((Path(folder) / 'curation.json').read_bytes()).get('items', {})
    included = [r for r in rows if isinstance(r, dict) and r.get('url') in chosen]
    rendered = LINK.findall(Path(digest).read_text(encoding='utf-8'))
    return [line('editor-kept', tally(cluster_urls(included))), line('rendered', tally(rendered))]
