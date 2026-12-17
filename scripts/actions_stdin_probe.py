"""One production batch request, synthetic inputs only. No gather, retry or publication."""
import os
import re
import secrets
import subprocess

import actions_editor as editor


# Fictional product names stay in DATA, not in the instructions or the CLI arguments.
ARTICLES = (
    ('Birchwave', 'adds offline speech recognition', 'The audio model transcribes short recordings on a laptop.'),
    ('Cloudquill', 'releases an AI evaluation library', 'The library compares generated summaries with reference text.'),
    ('Willowtext', 'adds a multilingual embedding model', 'The model supports retrieval across four languages.'),
)


def field_state(reply, key):
    if key not in reply:
        return 'absent'
    value = reply[key]
    if value is None:
        return 'null'
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, (str, list, dict)) and not value:
        return 'empty'
    return 'populated'


def id_state(reply, rows):
    if 'decisions' not in reply:
        return 'absent'
    if not isinstance(reply['decisions'], dict):
        return 'not-object'
    return 'exact' if set(reply['decisions']) == {r['id'] for r in rows} else 'mismatch'


def input_hint(reply):
    # Only a statement by the model, not proof of what the transport delivered.
    for key in ('error', 'refusal'):
        value = reply.get(key)
        fields = (value.get('code'), value.get('message')) if isinstance(value, dict) else (value,)
        for text in fields:
            if isinstance(text, str):
                words = re.sub(r'[_-]', ' ', text[:512].lower())
                if re.search(r'\b(no|missing|empty|absent) (editorial )?(stdin|input|brief|data)\b|'
                             r'\b(stdin|input|brief|data) (is |was )?(missing|empty|absent|not provided)\b', words):
                    return 'missing'
    return 'none'


def probe():
    # Fresh nonsequential IDs prevent a canned answer from demonstrating stdin delivery.
    if len(ARTICLES) != 3:
        return 'fixture'
    ids = secrets.SystemRandom().sample(range(10000, 100000), len(ARTICLES))
    rows = []
    for key, (name, headline, summary) in zip(ids, ARTICLES, strict=True):
        url = 'https://example.org/news/' + name.lower()
        rows.append(dict(id=str(key), url=url, source='Example News', tier='news',
                         title=f'{name} {headline}', summary=summary, source_count=1,
                         source_domains=['example.org'], flags=[], needs_translation=False,
                         source_urls=[dict(url=url, domain='example.org', source='Example News')]))
    reply = editor.ask('daily', editor.batch_prompt(rows))
    # A null error and an explicit error both stop the editor. Report only their shape.
    print(f"error={field_state(reply, 'error')} refusal={field_state(reply, 'refusal')} "
          f"ids={id_state(reply, rows)} input_hint={input_hint(reply)}")
    decisions = editor._checked_batch(reply, rows)
    # The ID list is in the brief as well. Require evidence from the actual rows.
    for row, (name, _, _) in zip(rows, ARTICLES, strict=True):
        meta = decisions[row['id']]
        if 'exclude' in meta:
            return 'article-binding'
        text = meta['title'] + ' ' + meta['summary']
        matches = {product for product, _, _ in ARTICLES if re.search(rf'\b{product}\b', text, re.I)}
        if matches != {name}:
            return 'article-binding'
    return None


def main():
    if (os.getenv('GITHUB_ACTIONS') != 'true' or os.getenv('GITHUB_EVENT_NAME') != 'workflow_dispatch'
            or os.getenv('GITHUB_REPOSITORY') != 'brianbaldock/aigregator'
            or os.getenv('GITHUB_REF') != 'refs/heads/main' or not os.getenv('RUNNER_TEMP')):
        print('FAIL gate=context')
        return 1
    try:
        gate = probe()
    except subprocess.TimeoutExpired:
        gate = 'cli-timeout'
    except subprocess.CalledProcessError:
        gate = 'cli-exit'
    except Exception as exc:
        # Never log CLI output, response content, arbitrary keys or exception text.
        gate = editor.public_gate(exc) or 'unexpected'
    if gate is None:
        print(f'PASS articles={len(ARTICLES)}')
        return 0
    print(f'FAIL gate={gate}')
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
