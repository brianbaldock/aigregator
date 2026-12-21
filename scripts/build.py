#!/usr/bin/env python3
"""
AIgregator static site builder.

Reads markdown digests from digests/, renders them as HTML pages into docs/,
then regenerates index.html and archive.html.

Usage:
    python scripts/build.py
"""
from __future__ import annotations

from contextlib import contextmanager
import os
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

from edition_gates import Build, rejection

try:
    import markdown  # type: ignore
except ImportError:
    print(f"ERROR: pip install markdown (interpreter {sys.executable}, prefix {sys.prefix})", file=sys.stderr)
    sys.exit(rejection(Build.DEPENDENCY))

import scoring_policy as scoring

ROOT = Path(__file__).resolve().parent.parent
DIGESTS_DIR = ROOT / "digests"
WEEKLY_DIR = ROOT / "weekly"
DOCS_DIR = ROOT / "docs"
DOCS_DIGESTS = DOCS_DIR / "digests"
DOCS_WEEKLY = DOCS_DIR / "weekly"
TEMPLATES = ROOT / "templates"
CSS_FILES = [
    (TEMPLATES / "base.css", DOCS_DIR / "assets" / "base.css"),
    (TEMPLATES / "themes.css", DOCS_DIR / "assets" / "themes.css"),
    (TEMPLATES / "terminal.css", DOCS_DIR / "assets" / "terminal.css"),
]
JS_FILES = [
    (TEMPLATES / "app.js", DOCS_DIR / "assets" / "app.js"),
]
LOGO = DOCS_DIR / "assets" / "aigregator-logo.png"

# Cookieless analytics. Set to "" to disable site-wide.
GOATCOUNTER_URL = "https://aigregator.goatcounter.com/count"
GOATCOUNTER_SNIPPET = (
    f'<script data-goatcounter="{GOATCOUNTER_URL}" async src="//gc.zgo.at/count.js"></script>'
    if GOATCOUNTER_URL
    else ""
)

ASCII_BANNER = r"""
   _    ___  ____ ____  _____ ____    _  _____ ___  ____
  / \  |_ _|/ ___|  _ \| ____/ ___|  / \|_   _/ _ \|  _ \
 / _ \  | || |  _| |_) |  _|| |  _  / _ \ | || | | | |_) |
/ ___ \ | || |_| |  _ <| |__| |_| |/ ___ \| || |_| |  _ <
/_/   \_\___|\____|_| \_\_____\____/_/   \_\_| \___/|_| \_\
"""


def _og_image_dims(og_image: str) -> tuple[int, int, str]:
    """Return (width, height, mime) for a site-relative og:image.

    Read from the actual file rather than hardcoded, so the declared dimensions
    track the asset. Falls back to the known card geometry for absolute/remote
    URLs or if Pillow is unavailable -- the build must not break over a preview
    hint, but scripts/verify_seo.py separately FAILS if the declared values do
    not match the decoded image, so a wrong fallback cannot ship silently.
    """
    mime = "image/jpeg" if og_image.lower().endswith((".jpg", ".jpeg")) else "image/png"
    if og_image.startswith("http"):
        return 1200, 630, mime
    path = DOCS_DIR / og_image.lstrip("/")
    try:
        from PIL import Image  # local import: only the build needs it

        with Image.open(path) as im:
            return im.size[0], im.size[1], mime
    except Exception:
        return 1200, 630, mime


def html_shell(
    title: str,
    body: str,
    page_class: str = "",
    depth: int = 0,
    description: str = "Daily AI news digest, scored and cited. Generated each morning by an autonomous Hermes agent.",
    canonical_path: str = "",
    # 1200x630 baked card (tools/build_og_cover.py). The square logo previews
    # cropped or letterboxed on every platform and is 1.5MB; see verify_seo.py,
    # which gates the card's real dimensions rather than its mere existence.
    og_image: str = "assets/og-cover.jpg",
    extra_head: str = "",
    og_type: str = "website",
    noindex: bool = False,
) -> str:
    """depth=0 for pages in docs/ (index, archive, about). depth=1 for docs/digests/*."""
    prefix = "../" * depth
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    digest_count = len(list(DIGESTS_DIR.glob("*.md")))
    canonical_url = f"{SITE_URL}/{canonical_path.lstrip('/')}" if canonical_path else f"{SITE_URL}/"
    og_image_url = og_image if og_image.startswith("http") else f"{SITE_URL}/{og_image.lstrip('/')}"
    # Declare the card's REAL decoded dimensions, read from the file on disk, so
    # the declared size cannot drift from the asset (a stale width/height makes
    # platforms reserve the wrong box and reflow the preview).
    og_w, og_h, og_mime = _og_image_dims(og_image)
    full_title = f"{title} :: AIGREGATOR"
    desc_escaped = description.replace('"', "&quot;")
    robots_tag = (
        '<meta name="robots" content="noindex, follow">'
        if noindex
        else '<meta name="robots" content="index, follow, max-image-preview:large, max-snippet:-1">'
    )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{full_title}</title>
<meta name="description" content="{desc_escaped}">
<meta name="author" content="Brian Baldock">
<link rel="canonical" href="{canonical_url}">
{robots_tag}
<meta name="theme-color" content="#000000">

<!-- Open Graph -->
<meta property="og:type" content="{og_type}">
<meta property="og:site_name" content="AIGREGATOR">
<meta property="og:title" content="{full_title}">
<meta property="og:description" content="{desc_escaped}">
<meta property="og:url" content="{canonical_url}">
<meta property="og:image" content="{og_image_url}">
<meta property="og:image:width" content="{og_w}">
<meta property="og:image:height" content="{og_h}">
<meta property="og:image:type" content="{og_mime}">
<meta property="og:image:alt" content="AIGREGATOR — daily AI news digest, scored, clustered and cited">
<meta property="og:locale" content="en_US">

<!-- Twitter Card -->
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{full_title}">
<meta name="twitter:description" content="{desc_escaped}">
<meta name="twitter:image" content="{og_image_url}">

<link rel="stylesheet" href="{prefix}assets/base.css">
<link rel="stylesheet" href="{prefix}assets/themes.css">
<link rel="stylesheet" href="{prefix}assets/terminal.css">
<link rel="icon" href="{prefix}assets/aigregator-logo.png">
<link rel="apple-touch-icon" href="{prefix}assets/aigregator-logo.png">
<link rel="manifest" href="{prefix}manifest.webmanifest">
<link rel="alternate" type="application/rss+xml" title="AIgregator RSS" href="{prefix}feed.xml">
<link rel="alternate" type="application/atom+xml" title="AIgregator Atom" href="{prefix}atom.xml">
<link rel="alternate" type="application/feed+json" title="AIgregator per-story JSON Feed" href="{prefix}feed.json">
{GOATCOUNTER_SNIPPET}
{extra_head}
</head>
<body class="{page_class}" data-theme="phosphor">
<div class="wrap">

<div class="banner">
  <img src="{prefix}assets/aigregator-logo.png" alt="AIgregator mascot">
  <div class="banner-text">
    <h1>AIGREGATOR</h1>
    <div class="tag">// daily AI signal, scored and cited <span class="blink"></span></div>
    <div class="geocities-extras"><marquee scrollamount="6" style="color:#ffff00">★ WELCOME TO AIGREGATOR ★ EST. 2026 ★ BEST VIEWED IN NETSCAPE NAVIGATOR 4 ★ SIGN MY GUESTBOOK ★ NOW WITH 90% MORE TACOS ★</marquee></div>
  </div>
</div>

<div class="statusbar">
  <span><b>UPLINK:</b> {now}</span>
  <span><b>PACKETS:</b> {digest_count:03d}</span>
  <span><b>STATUS:</b> <span style="color:#00ff41">ONLINE</span></span>
</div>

<nav class="menu">
  <a href="{prefix}index.html">LATEST</a>
  <a href="{prefix}weekly/">WEEKLY</a>
  <a href="{prefix}archive.html">ARCHIVE</a>
  <a href="{prefix}about.html">ABOUT</a>
  <a href="{prefix}feed.xml">RSS</a>
  <a href="https://github.com/brianbaldock/AIgregator">SRC</a>
</nav>

{body}

<footer>
  <div class="counter">VISITORS :: 0x{abs(hash(now)) % 0xFFFFFF:06X}</div>
  <p>compiled by brian &amp; hermes :: built {now} :: <a href="https://github.com/brianbaldock/AIgregator" style="color:var(--green-dim)">view source</a></p>
  <p>no cookies. no trackers. no LLMs were harmed in the making of this page.</p>
</footer>

</div>
<script src="{prefix}assets/app.js"></script>
</body>
</html>
"""


def render_digest_md(md_text: str, slug: str = "") -> str:
    """Render markdown to HTML, then post-process to add score badges and per-story anchors."""
    # Preprocess: ensure a blank line before any list that follows a non-blank,
    # non-list line. The digest format puts "_stat line_\n- item" with no
    # gap, which sane_lists treats as paragraph continuation and collapses
    # the whole section into one <p>.
    fixed_lines: list[str] = []
    prev = ""
    for line in md_text.split("\n"):
        stripped = line.lstrip()
        is_list = stripped.startswith(("- ", "* ", "+ ")) or re.match(r"\d+\.\s", stripped)
        prev_stripped = prev.strip()
        prev_is_list = prev_stripped.startswith(("- ", "* ", "+ ")) or bool(re.match(r"\d+\.\s", prev_stripped))
        if is_list and prev_stripped and not prev_is_list:
            fixed_lines.append("")
        fixed_lines.append(line)
        prev = line
    md_text = "\n".join(fixed_lines)

    html = markdown.markdown(md_text, extensions=["extra", "sane_lists"])

    # Score badges: turn [N] at start of list item or paragraph into a span
    def score_repl(m: re.Match) -> str:
        n = int(m.group(1))
        cls = "score"
        if n >= 7:
            cls += " hot"
        elif n >= 5:
            cls += " fresh"
        return f'<span class="{cls}">{n:02d}</span>'

    html = re.sub(r"\[(\d+)\]", score_repl, html)

    # Per-story permalinks: add id + copy-link anchor to <li> items in the first <ol>
    # (the TL;DR list). Pattern: <li>...<strong>Title.</strong>... -> id="story-N"
    story_counter = {"n": 0}

    def li_with_anchor(m: re.Match) -> str:
        story_counter["n"] += 1
        n = story_counter["n"]
        anchor_id = f"story-{n}"
        link_html = f' <a class="story-link" href="#{anchor_id}" title="Permalink to this story">¶</a>'
        return f'<li id="{anchor_id}">{m.group(1)}{link_html}'

    # Only process the first <ol> (TL;DR section) — find it and rewrite its <li>s
    ol_match = re.search(r"(<ol>)(.*?)(</ol>)", html, re.DOTALL)
    if ol_match:
        ol_inner = re.sub(r"<li>(.*?)(?=</li>)", li_with_anchor, ol_match.group(2), flags=re.DOTALL)
        html = html[: ol_match.start()] + ol_match.group(1) + ol_inner + ol_match.group(3) + html[ol_match.end():]

    # Add ids to h2/h3 so section deep-links work
    def heading_id(m: re.Match) -> str:
        tag, content = m.group(1), m.group(2)
        # slug from content: strip tags, lowercase, keep word chars
        plain = re.sub(r"<[^>]+>", "", content)
        plain = re.sub(r"[^\w\s-]", "", plain).strip().lower()
        hid = re.sub(r"[\s_]+", "-", plain)[:48] or f"section-{hash(content) & 0xffff:x}"
        link = f' <a class="permalink" href="#{hid}" title="Permalink">#</a>'
        return f'<{tag} id="{hid}">{content}{link}</{tag}>'

    html = re.sub(r"<(h[123])>(.*?)</\1>", heading_id, html)
    return html


def slug_for(path: Path) -> str:
    """digests/2026-05-12.md -> 2026-05-12"""
    return path.stem


def build_digest_pages() -> list[dict]:
    """Render each markdown digest. Returns list of dicts with slug/title/preview/meta."""
    DOCS_DIGESTS.mkdir(parents=True, exist_ok=True)
    entries: list[dict] = []
    total_warnings = 0
    # First pass: collect meta + clean text per digest (oldest -> newest order)
    digests_data: list[dict] = []
    for md in sorted(DIGESTS_DIR.glob("*.md")):
        slug = slug_for(md)
        text = md.read_text(encoding="utf-8")
        text, warns = strip_bare_domain_citations(text)
        if warns:
            print(f"[{slug}] cleaned {len(warns)} bare-domain citation(s):")
            for w in warns:
                print(w)
            total_warnings += len(warns)
        # Structural URL validation — catch hallucinated/malformed citations
        # (doubled paths, doubled schemes, reddit thread URLs ending in .rss).
        url_issues = validate_citation_urls(text, slug)
        reasons = {Build.URL_STRUCTURE} if url_issues else set()
        # Live HEAD/GET check of every cited URL — only on the NEWEST digest
        # to keep builds fast. Older digests already passed this check when
        # they were first built and live-link rot is monitored separately
        # by the weekly lychee cron. The Bluesky AppView check is likewise a
        # LIVE check (it hits api.bsky.app), so it is gated to newest too:
        # otherwise a transient 400 / late NotFound on an OLD post's rkey
        # (validated the day it shipped) would abort every future publish
        # under AIGREGATOR_STRICT_URLS. Static structural checks
        # (validate_citation_urls) still run on all digests.
        is_newest = (md == sorted(DIGESTS_DIR.glob("*.md"))[-1])
        if is_newest:
            bluesky = validate_bluesky_urls(text, slug)
            if bluesky:
                reasons.add(Build.URL_BLUESKY)
            url_issues += bluesky
            url_issues += validate_links_live(text, slug, reasons=reasons)
        if url_issues:
            print(f"[{slug}] ⚠ {len(url_issues)} suspicious citation URL(s):")
            for issue in url_issues:
                print(f"  {issue}")
            total_warnings += len(url_issues)
            if os.environ.get("AIGREGATOR_STRICT_URLS"):
                message = (f"[{slug}] strict URL validation failed \u2014 "
                           "fix the citations or unset AIGREGATOR_STRICT_URLS")
                raise SystemExit(rejection(min(reasons, default=Build.URL_LIVE), message))
        meta = extract_digest_meta(text)
        digests_data.append({"slug": slug, "text": text, "meta": meta, "md_path": md})

    # Second pass: render with knowledge of previous day for diff
    prev_tldr_set: set[str] = set()
    for i, d in enumerate(digests_data):
        slug, text, meta = d["slug"], d["text"], d["meta"]

        # Yesterday-diff: how many TL;DR titles carried over vs are new
        cur_titles = {t.lower()[:50] for t in meta["tldr"]}
        carryover = len(cur_titles & prev_tldr_set) if prev_tldr_set else 0
        new_count = len(cur_titles) - carryover if cur_titles else 0
        diff_html = ""
        if prev_tldr_set:
            diff_html = (
                f'<div class="diff-strip">'
                f'<span class="diff-new">↑ {new_count} new</span> · '
                f'<span class="diff-carry">↻ {carryover} carryover from yesterday</span>'
                f'</div>'
            )
        prev_tldr_set = cur_titles

        # Source diversity badge
        diversity_html = ""
        if meta["diversity_warn"]:
            top = next(iter(meta["sources"])) if meta["sources"] else "?"
            diversity_html = (
                f'<div class="diversity-badge" title="More than 40% of citations come from a single source">'
                f'⚠ THIN SIGNAL · {meta["top_source_share"]}% from {top}'
                f'</div>'
            )

        body_html = render_digest_md(text)

        # Reading time (200 wpm) + share strip
        word_count = len(re.findall(r"\b\w+\b", text))
        read_min = max(1, round(word_count / 200))
        share_url = f"{SITE_URL}/digests/{slug}.html"
        from urllib.parse import quote
        share_text = quote(f"AIgregator daily digest — {slug}")
        meta_strip = f"""<div class="meta-strip">
  <span class="meta-item">📖 {read_min} min read · {word_count:,} words · 📡 {meta['total_sources']} unique sources</span>
  <span class="meta-share">
    <span class="meta-label">SHARE:</span>
    <a href="https://twitter.com/intent/tweet?text={share_text}&amp;url={quote(share_url)}" target="_blank" rel="noopener" title="Share on X">X</a>
    <a href="https://bsky.app/intent/compose?text={share_text}%20{quote(share_url)}" target="_blank" rel="noopener" title="Share on Bluesky">BSKY</a>
    <a href="https://www.linkedin.com/sharing/share-offsite/?url={quote(share_url)}" target="_blank" rel="noopener" title="Share on LinkedIn">LI</a>
    <a href="#" class="copy-link" data-url="{share_url}" title="Copy link">COPY</a>
  </span>
</div>"""
        body_html = meta_strip + diff_html + diversity_html + body_html

        title_match = re.search(r"^#\s+(.+)$", text, re.MULTILINE)
        title = title_match.group(1).strip() if title_match else slug
        first_line = re.sub(r"[#*_`\[\]()]", "", text.split("\n", 1)[0]).strip()[:120]

        # Real subtitle for SEO description (the italic line right under # title)
        subtitle_match = re.search(r"^[*_]([^*_\n]{20,300})[*_]\s*$", text, re.MULTILINE)
        description = subtitle_match.group(1).strip() if subtitle_match else ""
        # The stats line ("5 items · 🔴 -0.4 sentiment") also matches the italic
        # pattern but is useless as a search snippet. Reject it and fall back.
        if re.match(r"^\s*\d+\s+items?\s*[·|]", description) or len(description) < 40:
            # Best available snippet: the top TL;DR story headlines (bold text),
            # which are the actual topics a searcher would match on.
            tldr_block = re.split(r"^##\s", text, flags=re.MULTILINE)
            heads: list[str] = []
            for blk in tldr_block:
                if blk.lstrip().startswith("⚡ TL;DR"):
                    heads = re.findall(r"\*\*(.+?)\.?\*\*", blk)
                    break
            if not heads:
                heads = re.findall(r"\*\*(.+?)\.?\*\*", text)
            topics = "; ".join(h.strip().rstrip(".") for h in heads[:3])
            description = (
                f"AI news for {slug}: {topics}."
                if topics
                else f"AI news digest for {slug} — scored and cited AI headlines "
                     f"from across the industry, published by AIgregator."
            )
        description = description[:280]

        # JSON-LD Article schema
        import json as _json
        ld = {
            "@context": "https://schema.org",
            "@type": "NewsArticle",
            "headline": title,
            "datePublished": f"{slug}T07:00:00-07:00",
            "dateModified": f"{slug}T14:00:00Z",
            "author": {"@type": "Person", "name": "Brian Baldock + Hermes (autonomous agent)"},
            "publisher": {
                "@type": "Organization",
                "name": "AIGREGATOR",
                "logo": {"@type": "ImageObject", "url": f"{SITE_URL}/assets/aigregator-logo.png"},
            },
            "description": description,
            "url": f"{SITE_URL}/digests/{slug}.html",
            "wordCount": word_count,
        }
        ld_script = f'<script type="application/ld+json">{_json.dumps(ld)}</script>'

        page = html_shell(
            title=slug,
            body=f'<article class="digest" data-pagefind-body>{body_html}</article>',
            page_class="digest-page",
            depth=1,
            description=description,
            canonical_path=f"digests/{slug}.html",
            og_type="article",
            extra_head=ld_script,
        )
        out = DOCS_DIGESTS / f"{slug}.html"
        out.write_text(page, encoding="utf-8")
        entries.append({
            "slug": slug,
            "title": title,
            "preview": first_line,
            "meta": meta,
            "read_min": read_min,
            "word_count": word_count,
        })

    # Reverse so callers (index/archive) get newest first
    entries.reverse()
    return entries


def build_bbs_manifest(entries: list[dict]) -> None:
    """Emit docs/bbs/manifest.json — articles as plaintext BBS messages.

    Consumed by /bbs/ (the Nostalgia theme interactive experience). Boards
    are hard-coded for now since AIgregator only has one content type.
    Add more boards (e.g. "lab releases" / "policy") later by filtering
    entries by tags.
    """
    import json as _json

    bbs_dir = DOCS_DIR / "bbs"
    bbs_dir.mkdir(parents=True, exist_ok=True)

    boards = [
        {"id": "news",    "name": "AI NEWS",        "description": "Daily digest, freshest first"},
        {"id": "archive", "name": "ARCHIVES",       "description": "All past issues"},
        {"id": "about",   "name": "ABOUT THIS BBS", "description": "Sysop, history, credits"},
    ]

    articles = []
    # entries are newest-first from build_digest_pages
    for i, e in enumerate(entries):
        slug = e["slug"]
        md_path = DIGESTS_DIR / f"{slug}.md"
        if not md_path.exists():
            continue
        text = md_path.read_text(encoding="utf-8")

        # Strip the H1 title line (we expose title separately)
        body_md = re.sub(r"^#\s+.+\n", "", text, count=1)
        # Plaintext: drop images, drop link URLs (keep text), drop bold/italic/code chars
        plain = body_md
        plain = re.sub(r"!\[[^\]]*\]\([^)]+\)", "", plain)                # images
        plain = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1 [\1]", plain)       # links → "text [text]"
        plain = re.sub(r"`{1,3}([^`]*)`{1,3}", r"\1", plain)              # inline + fenced code
        plain = re.sub(r"\*\*([^*]+)\*\*", r"\1", plain)                  # bold
        plain = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"\1", plain)       # italic
        plain = re.sub(r"_([^_\n]+)_", r"\1", plain)                      # alt italic
        plain = re.sub(r"^>\s?", "    ", plain, flags=re.MULTILINE)       # blockquote → indent
        plain = re.sub(r"\n{3,}", "\n\n", plain).strip()

        # Summary: first non-empty paragraph after stripping H1
        summary = ""
        for para in plain.split("\n\n"):
            p = para.strip()
            if p and not p.startswith("#") and not p.startswith("---"):
                summary = re.sub(r"\s+", " ", p)[:240]
                break

        # Themes/tags pulled from existing meta extraction
        tags = list((e.get("meta") or {}).get("themes", {}).keys())[:8]

        articles.append({
            "id": slug,
            "board": "news" if i == 0 else "archive",  # newest in NEWS, rest in ARCHIVES
            "title": e["title"],
            "date": slug,                              # YYYY-MM-DD slug
            "summary": summary,
            "body_text": plain,
            "tags": tags,
            "word_count": e.get("word_count", 0),
            "read_min": e.get("read_min", 1),
            "url": f"/digests/{slug}.html",
        })

    payload = {
        "version": 1,
        "generated_at": __import__("datetime").datetime.utcnow().isoformat() + "Z",
        "site": SITE_URL,
        "boards": boards,
        "articles": articles,
    }
    out = bbs_dir / "manifest.json"
    out.write_text(_json.dumps(payload, indent=2), encoding="utf-8")
    print(f"built bbs/manifest.json — {len(articles)} article(s), {len(boards)} board(s)")


def _site_ld(extra: list[dict] | None = None) -> str:
    """JSON-LD for the shell pages (index, archive, about, weekly index).

    Only claims things that are TRUE: this is a periodical publication with a
    search-free static archive, authored by one person and generated by an
    agent. No NewsMediaOrganization (implies an editorial org that does not
    exist), no fabricated ratings, no Person credentials we cannot support.
    Digest and weekly pages carry their own richer per-page blocks.
    """
    import json as _json

    blocks: list[dict] = [
        {
            "@context": "https://schema.org",
            "@type": "WebSite",
            "@id": f"{SITE_URL}/#website",
            "url": f"{SITE_URL}/",
            "name": "AIgregator",
            "description": (
                "Daily AI news digest, scored and cited. Generated each "
                "morning by an autonomous Hermes agent."
            ),
            "inLanguage": "en",
            "publisher": {"@id": f"{SITE_URL}/#person"},
        },
        {
            "@context": "https://schema.org",
            "@type": "Person",
            "@id": f"{SITE_URL}/#person",
            "name": "Brian Baldock",
            "url": "https://www.linkedin.com/in/bbaldock",
        },
    ]
    blocks.extend(extra or [])
    return "\n".join(
        f'<script type="application/ld+json">{_json.dumps(b)}</script>' for b in blocks
    )


def build_index(entries: list[dict]) -> None:
    if not entries:
        body = """
<article class="digest">
<h2>// FEED INITIALIZING</h2>
<p>No digests yet. The first transmission drops at 0700 Pacific.</p>
<p>Stay frosty.</p>
</article>
"""
    else:
        latest_slug = entries[0]["slug"]
        latest_html = (DOCS_DIGESTS / f"{latest_slug}.html").read_text(encoding="utf-8")
        m = re.search(r'(<article class="digest"[^>]*>.*?</article>)', latest_html, re.DOTALL)
        body = m.group(1) if m else "<p>render error</p>"

    page = html_shell(
        title="latest",
        body=body,
        canonical_path="",
        description="The latest AIgregator daily AI news digest. Frontier-lab releases, policy moves, prediction markets, and cool projects — scored and cited.",
        extra_head=_site_ld(),
    )
    (DOCS_DIR / "index.html").write_text(page, encoding="utf-8")


ARCHIVE_HOT_YEARS = 2
_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


def _archive_tree(entries: list[dict], link_prefix: str, open_first: bool = True) -> str:
    """Render entries (newest first) as Year > Month > file, FTP-listing style.

    Months are <details> so collapsing needs no JS. Each file is still a
    tr[data-themes] row so the live filter keeps working unchanged.
    """
    out: list[str] = []
    cur_year = cur_month = None
    first = True
    for e in entries:
        y, m = e["slug"][:4], e["slug"][5:7]
        if y != cur_year:
            if cur_month is not None:
                out.append("</tbody></table></details>")
                cur_month = None
            if cur_year is not None:
                out.append("</div>")
            n_year = sum(1 for x in entries if x["slug"][:4] == y)
            out.append(f'<div class="arch-year" data-year="{y}"><div class="arch-dir">drwxr-xr-x  {y}/ '
                       f'<span class="arch-count">({n_year} files)</span></div>')
            cur_year = y
        if m != cur_month:
            if cur_month is not None:
                out.append("</tbody></table></details>")
            n_month = sum(1 for x in entries if x["slug"][:7] == e["slug"][:7])
            label = f"{m}-{_MONTHS[int(m) - 1]}"
            attr = " open" if (first and open_first) else ""
            out.append(f'<details class="arch-month" data-month="{y}-{m}"{attr}>'
                       f'<summary>drwxr-xr-x  {label}/ <span class="arch-count">({n_month} files)</span></summary>'
                       f'<table><tbody>')
            cur_month = m
            first = False
        themes_attr = ",".join(e["meta"]["themes"].keys())
        warn_html = ' <span class="diversity-tag" title="thin signal">⚠</span>' if e["meta"]["diversity_warn"] else ""
        out.append(
            f'<tr data-themes="{themes_attr}" data-slug="{e["slug"]}">'
            f'<td><span class="arch-perm">-rw-r--r--</span> {e["slug"]}</td>'
            f'<td><a href="{link_prefix}digests/{e["slug"]}.html">{e["title"]}</a>'
            f'{warn_html}'
            f' <span class="archive-meta">📖 {e["read_min"]}m · 📡 {e["meta"]["total_sources"]}</span></td>'
            f'</tr>'
        )
    if cur_month is not None:
        out.append("</tbody></table></details>")
    if cur_year is not None:
        out.append("</div>")
    return "\n".join(out)


def build_archive(entries: list[dict]) -> None:
    # Build archive.json sidecar for client-side filtering
    import json
    archive_data = [
        {
            "slug": e["slug"],
            "title": e["title"],
            "themes": list(e["meta"]["themes"].keys()),
            "sources": list(e["meta"]["sources"].keys())[:5],
            "diversity_warn": e["meta"]["diversity_warn"],
            "read_min": e["read_min"],
        }
        for e in entries
    ]
    (DOCS_DIR / "archive.json").write_text(json.dumps(archive_data, indent=2), encoding="utf-8")

    # Year split keeps archive.html bounded (~2 years of rows) however old the
    # site gets. Older years move to archive/YYYY.html, one page per year.
    by_year: dict[str, list[dict]] = {}
    for e in entries:
        by_year.setdefault(e["slug"][:4], []).append(e)
    years = sorted(by_year, reverse=True)
    hot_years, older_years = years[:ARCHIVE_HOT_YEARS], years[ARCHIVE_HOT_YEARS:]
    hot = [e for e in entries if e["slug"][:4] in hot_years]

    # Collect all themes for filter chips
    from collections import Counter
    all_themes: Counter = Counter()
    for e in hot:
        for t in e["meta"]["themes"]:
            all_themes[t] += 1
    theme_chips = "".join(
        f'<button class="filter-chip" data-theme="{t}">{t} <span class="chip-count">{c}</span></button>'
        for t, c in all_themes.most_common(20)
    )

    rows = _archive_tree(hot, link_prefix="")
    if older_years:
        rows += "\n" + "\n".join(
            f'<div class="arch-year arch-year-link">drwxr-xr-x  '
            f'<a href="archive/{y}.html">{y}/</a> '
            f'<span class="arch-count">({len(by_year[y])} files)</span></div>'
            for y in older_years
        )
    if not entries:
        rows = '<p><em>// no transmissions logged yet</em></p>'
    pagefind_ui = """  <details class="fulltext-search">
    <summary>🔎 full-text search across all digests</summary>
    <link rel="stylesheet" href="_pagefind/pagefind-ui.css">
    <script src="_pagefind/pagefind-ui.js"></script>
    <div id="search"></div>
    <script>
      window.addEventListener("DOMContentLoaded", function () {
        if (window.PagefindUI) {
          new PagefindUI({ element: "#search", showSubResults: true, resetStyles: false });
        }
      });
    </script>
  </details>"""

    older_note = (f" · live filter covers {', '.join(hot_years)}; use full-text search for every year"
                  if older_years else "")
    body = f"""
<article class="archive">
<h2 style="font-family:'VT323',monospace;color:var(--amber);font-size:28px;margin-top:0;">// ARCHIVE.DIR</h2>
<div class="archive-controls">
  <input type="search" id="archive-search" placeholder="filter by date/title (live)..." autocomplete="off">
{pagefind_ui}
  <div class="filter-chips">
    <button class="filter-chip filter-clear" data-theme="">all</button>
    {theme_chips}
  </div>
  <div class="archive-stats"><span id="archive-count">{len(hot)}</span> / {len(hot)} transmissions shown{older_note}</div>
</div>
<div class="arch-path">/pub/aigregator/archive/</div>
<div id="archive-body" class="arch-tree">
{rows}
</div>
</article>
"""
    page = html_shell(
        title="archive",
        body=body,
        canonical_path="archive.html",
        description="Browse every AIgregator daily AI news digest. Filter by theme or full-text search across the archive.",
        extra_head=_site_ld([
            {
                "@context": "https://schema.org",
                "@type": "CollectionPage",
                "url": f"{SITE_URL}/archive.html",
                "name": "AIgregator archive",
                "isPartOf": {"@id": f"{SITE_URL}/#website"},
                # Count is derived from the same `entries` the table renders, so
                # the claim cannot drift from the page.
                "mainEntity": {
                    "@type": "ItemList",
                    "numberOfItems": len(entries),
                    "itemListElement": [
                        {
                            "@type": "ListItem",
                            "position": i,
                            "url": f"{SITE_URL}/digests/{e['slug']}.html",
                            "name": e.get("title") or e["slug"],
                        }
                        for i, e in enumerate(entries[:50], start=1)
                    ],
                },
            }
        ]),
    )
    (DOCS_DIR / "archive.html").write_text(page, encoding="utf-8")

    (DOCS_DIR / "archive").mkdir(exist_ok=True)
    for stale in (DOCS_DIR / "archive").glob("*.html"):
        if stale.stem not in older_years:
            stale.unlink()
    for y in older_years:
        ys = by_year[y]
        ybody = f"""
<article class="archive">
<h2 style="font-family:'VT323',monospace;color:var(--amber);font-size:28px;margin-top:0;">// ARCHIVE.DIR/{y}</h2>
<div class="arch-path">/pub/aigregator/archive/{y}/</div>
<div class="arch-tree">
<div class="arch-year arch-year-link">drwxr-xr-x  <a href="../archive.html">../</a></div>
{_archive_tree(ys, link_prefix="../", open_first=False)}
</div>
</article>
"""
        ypage = html_shell(
            title=f"archive {y}",
            body=ybody,
            depth=1,
            canonical_path=f"archive/{y}.html",
            description=f"Every AIgregator daily AI news digest published in {y}, organized by month.",
            extra_head=_site_ld([{
                "@context": "https://schema.org",
                "@type": "CollectionPage",
                "url": f"{SITE_URL}/archive/{y}.html",
                "name": f"AIgregator archive {y}",
                "isPartOf": {"@id": f"{SITE_URL}/#website"},
                "mainEntity": {"@type": "ItemList", "numberOfItems": len(ys)},
            }]),
        )
        (DOCS_DIR / "archive" / f"{y}.html").write_text(ypage, encoding="utf-8")


def archive_older_years(entries: list[dict]) -> list[str]:
    """Years that live on archive/YYYY.html instead of archive.html."""
    years = sorted({e["slug"][:4] for e in entries}, reverse=True)
    return years[ARCHIVE_HOT_YEARS:]


from site_config import SITE_URL  # noqa: E402  single source of truth

# Domains where a bare URL (root path only) is almost certainly a "I couldn't
# find the deep link" placeholder rather than a real citation.
BARE_DOMAIN_BLOCKLIST = {
    "reuters.com", "www.reuters.com",
    "apnews.com", "www.apnews.com", "ap.org",
    "bloomberg.com", "www.bloomberg.com",
    "news.google.com",
    "ft.com", "www.ft.com",
    "wsj.com", "www.wsj.com",
    "nytimes.com", "www.nytimes.com",
    "cnbc.com", "www.cnbc.com",
    "techcrunch.com",
    "theverge.com", "www.theverge.com",
    "wired.com", "www.wired.com",
    "arstechnica.com",
}


def strip_bare_domain_citations(md_text: str) -> tuple[str, list[str]]:
    """Remove markdown link refs that point at bare-domain homepages.
    Returns (cleaned_md, warnings)."""
    from urllib.parse import urlparse
    warnings: list[str] = []

    def link_repl(m: re.Match) -> str:
        label, url = m.group(1), m.group(2)
        try:
            p = urlparse(url)
        except ValueError:
            return m.group(0)
        host = p.netloc.lower()
        path = p.path.strip("/")
        # Bare = no path or path is just a slash
        if host in BARE_DOMAIN_BLOCKLIST and not path:
            warnings.append(f"  bare-domain citation stripped: [{label}]({url})")
            # Replace with plain label so the sentence still reads
            return label
        return m.group(0)

    cleaned = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", link_repl, md_text)
    # Tidy up dangling ", " or "(  )" left by removed links
    cleaned = re.sub(r",\s*,", ",", cleaned)
    cleaned = re.sub(r"\(\s*,\s*", "(", cleaned)
    cleaned = re.sub(r",\s*\)", ")", cleaned)
    cleaned = re.sub(r"\(\s*\)", "", cleaned)
    return cleaned, warnings


def validate_bluesky_urls(md_text: str, slug: str = "") -> list[str]:
    """Live-check Bluesky post URLs against the public AppView API to catch
    hallucinated rkeys. The web UI returns HTTP 200 for any rkey (SPA shell)
    so lychee can't detect these — but the JSON API correctly returns
    `{"error":"NotFound"}`. Cheap, no auth, ~50ms per post.

    Disabled if AIGREGATOR_SKIP_LIVE_CHECKS=1 (offline builds, fast local
    iteration). Failures are warnings unless AIGREGATOR_STRICT_URLS=1.
    """
    if os.environ.get("AIGREGATOR_SKIP_LIVE_CHECKS"):
        return []
    import json as _json
    import urllib.parse, urllib.request
    issues: list[str] = []
    BSKY_RE = re.compile(
        r"\[([^\]]+)\]\(https?://bsky\.app/profile/([^/\s]+)/post/([^)\s]+)\)"
    )
    seen = set()
    for m in BSKY_RE.finditer(md_text):
        label, handle, rkey = m.group(1), m.group(2), m.group(3)
        key = (handle, rkey)
        if key in seen:
            continue
        seen.add(key)
        # Resolve handle → DID
        try:
            req = urllib.request.Request(
                f"https://api.bsky.app/xrpc/com.atproto.identity.resolveHandle"
                f"?handle={urllib.parse.quote(handle)}",
                headers={"User-Agent": "AIgregator-LinkCheck/1.0"},
            )
            with urllib.request.urlopen(req, timeout=8) as r:
                did = _json.loads(r.read()).get("did")
        except Exception as e:
            issues.append(f"{slug}: bsky handle unresolvable @{handle}: {e}")
            continue
        if not did:
            issues.append(f"{slug}: bsky handle returned no DID: @{handle}")
            continue
        # Verify post exists
        uri = f"at://{did}/app.bsky.feed.post/{rkey}"
        try:
            req = urllib.request.Request(
                f"https://api.bsky.app/xrpc/app.bsky.feed.getPostThread"
                f"?uri={urllib.parse.quote(uri)}",
                headers={"User-Agent": "AIgregator-LinkCheck/1.0"},
            )
            with urllib.request.urlopen(req, timeout=8) as r:
                body = r.read().decode("utf-8", errors="replace")
        except Exception as e:
            issues.append(f"{slug}: bsky API error for [{label}]: {e}")
            continue
        if '"error":"NotFound"' in body or '"error": "NotFound"' in body:
            issues.append(
                f"{slug}: HALLUCINATED bsky post (handle exists, rkey doesn't): "
                f"[{label}](https://bsky.app/profile/{handle}/post/{rkey})"
            )
    return issues


# Domains that aggressively bot-block. We don't trust their non-200 responses
# as proof of a dead link — humans see the URL fine in a real browser.
# For these, 401/403/405/429 are ACCEPTED. Real 404 from them is still a 404.
BOT_WALLED_DOMAINS = {
    "reddit.com", "old.reddit.com", "www.reddit.com",
    "x.com", "twitter.com", "www.twitter.com",
    "ft.com", "www.ft.com", "ig.ft.com",
    "apnews.com", "www.apnews.com",
    "wsj.com", "www.wsj.com", "deloitte.wsj.com",
    "nytimes.com", "www.nytimes.com",
    "bloomberg.com", "www.bloomberg.com",
    "reuters.com", "www.reuters.com",
    "economist.com", "www.economist.com",
    "linkedin.com", "www.linkedin.com",
    "cacm.acm.org",
    "politico.com", "www.politico.com",
    "stratechery.com",
    "openai.com", "www.openai.com",
    "anthropic.com", "www.anthropic.com",
    "ai.meta.com", "meta.com", "www.meta.com",
    "news.ycombinator.com",
    # PerimeterX px-captcha 403 to non-browser clients (2026-10-23).
    "seekingalpha.com", "www.seekingalpha.com",
    # SEC EDGAR 403s undeclared browser UAs; 200 with a contact UA (2026-10-26).
    "sec.gov", "www.sec.gov",
}

# Bot-walled by suffix (per-publication subdomains). Substack serves 403 to
# non-browser clients on every <publication>.substack.com host while humans
# read the post fine; AI writers publish there constantly. A genuinely dead
# post still returns 404, so this only suppresses the false-positive 403.
BOT_WALLED_SUFFIXES = (
    ".substack.com",
)


# Signatures of bot-management challenges, taken from real 401/403 responses
# (Reuters/WSJ: DataDome headers + captcha-delivery body; Economist: Cloudflare
# cf-mitigated: challenge + "Just a moment"). A response carrying one is a wall
# in front of the checker, not evidence about the link. Generic page titles
# count only next to a Cloudflare header, so a publisher's own "access
# required" page is not mistaken for a challenge.
_WALL_HEADERS = ("cf-mitigated", "x-datadome", "x-dd-b", "x-vercel-mitigated",
                 "x-amzn-waf-action", "x-iinfo", "x-sucuri-id")
_WALL_SERVERS = ("akamaighost", "datadome", "sucuri")
_WALL_COOKIE = re.compile(r"(?:^|[,;\s])(?:_px\w*|datadome|incap_ses\w*|visid_incap\w*)=", re.I)
_WALL_BODY = ("captcha-delivery", "/cdn-cgi/challenge-platform/", "cf-chl-", "px-captcha",
              "incapsula incident id")
_CLOUDFLARE_TITLES = ("<title>just a moment", "<title>attention required")
_AKAMAI_DENIAL = re.compile(r"access denied.*reference #\d+\.[0-9a-f]+", re.S)
# A 429 gets one GET retry after Retry-After (capped); a persistent 429 is a
# rate limit on the checker, so it is transient like a 5xx, not a broken link.
LINK_RETRY_AFTER_CAP = 5.0
LINK_RETRY_AFTER_DEFAULT = 1.0
_OK_STATUSES = (200, 201, 202, 203, 204, 206, 301, 302, 303, 307, 308)
# One root probe per host per build, so our own requests do not pile onto a
# host and so concurrent workers agree on the answer.
_ROOT_STATUS: dict[str, int | None] = {}
_ROOT_LOCK = __import__("threading").Lock()


def _wall_signature(headers, body: bytes) -> bool:
    cloudflare = False
    if headers is not None:
        names = {k.lower() for k in headers.keys()}
        if names & set(_WALL_HEADERS):
            return True
        server = (headers.get("Server") or "").lower()
        if any(s in server for s in _WALL_SERVERS):
            return True
        if any(_WALL_COOKIE.search(c) for c in (headers.get_all("Set-Cookie") or [])):
            return True
        cloudflare = server == "cloudflare" or "cf-ray" in names
    text = (body or b"")[:4096].decode("utf-8", "replace").lower()
    if any(m in text for m in _WALL_BODY):
        return True
    if cloudflare and any(m in text for m in _CLOUDFLARE_TITLES):
        return True
    return bool(_AKAMAI_DENIAL.search(text))


def _retry_after(headers) -> float:
    try:
        value = float((headers.get("Retry-After") if headers is not None else None) or LINK_RETRY_AFTER_DEFAULT)
    except (TypeError, ValueError):
        value = LINK_RETRY_AFTER_DEFAULT
    return max(0.0, min(value, LINK_RETRY_AFTER_CAP))


def _check_one_url(url: str, label: str, timeout: int = 12) -> tuple[Build | None, str | None]:
    """Return a fixed category separately from the private diagnostic detail.

    Only evidence about the link fails a build: 404/410, malformed or unexpected
    responses, and a 401/403 that is specific to this URL. A challenge from a
    bot-management vendor, a host that refuses the checker on its root page too,
    and a persistent 429 describe the checker's network, which on a GitHub
    runner differs from a reader's. Those passes are recorded as "walled".
    """
    import time
    import urllib.parse, urllib.request, urllib.error
    try:
        parts = urllib.parse.urlparse(url)
        host = parts.netloc.lower()
    except Exception:
        return Build.URL_LIVE, "unparseable URL"
    bot_walled = host in BOT_WALLED_DOMAINS or host.endswith(BOT_WALLED_SUFFIXES)
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (X11; Linux x86_64; rv:120.0) "
            "Gecko/20100101 Firefox/120.0"
        ),
        "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }

    def fetch(method: str, target: str = url):
        """(status, error, headers, body, final_url). Body: one bounded read, GET only."""
        try:
            req = urllib.request.Request(target, headers=headers, method=method)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, None, getattr(r, "headers", None), b"", getattr(r, "url", None) or target
        except urllib.error.HTTPError as e:
            body = b""
            if method == "GET":
                try:
                    fp = getattr(e, "fp", None)
                    body = (fp.read1(4096) if hasattr(fp, "read1") else e.read(4096)) or b""
                except Exception:
                    body = b""
            return e.code, None, e.headers, body, getattr(e, "url", None) or target
        except Exception as e:
            return None, f"{type(e).__name__}: {e}", None, b"", target

    def root_status(final_url: str):
        try:
            final = urllib.parse.urlparse(final_url)
            root = f"{final.scheme}://{final.hostname}" + (f":{final.port}" if final.port else "") + "/"
        except ValueError:
            return None
        with _ROOT_LOCK:
            if root in _ROOT_STATUS:
                return _ROOT_STATUS[root]
        got = fetch("GET", root)[0]
        with _ROOT_LOCK:
            return _ROOT_STATUS.setdefault(root, got)

    status, err, resp_headers, body, final_url = fetch("HEAD")
    if status not in _OK_STATUSES:
        # Many CDNs and origins mishandle HEAD from non-browsers; GET decides.
        status, err, resp_headers, body, final_url = fetch("GET")
    if status == 429 and not bot_walled:
        time.sleep(_retry_after(resp_headers))
        status, err, resp_headers, body, final_url = fetch("GET")
        if status == 429:
            _record_link_failure(url, "walled")
            return None, "transient: HTTP 429 rate limited after one retry"

    if err and status is None:
        return None, f"transient: {err}"
    if status in _OK_STATUSES:
        return None, None
    if status in (400, 401, 403, 405, 429) and bot_walled:
        # These hosts UA-sniff or reject HEAD (Meta AI serves 400 to
        # non-Chrome UAs; others 401/403/405/429). Real 404/410 still fails.
        return None, None
    if status in (401, 403):
        if _wall_signature(resp_headers, body):
            _record_link_failure(final_url, "walled")
            return None, None
        root = root_status(final_url)
        if root in (401, 403, 429):
            # The whole host refuses the checker: a network wall, not link rot.
            _record_link_failure(final_url, "walled")
            return None, None
        if root is None or 500 <= root < 600:
            # No answer about the host either way; treat like any transient error.
            _record_link_failure(final_url, "walled")
            return None, f"transient: HTTP {status} and the host root answered {root}"
        return Build.URL_ACCESS, f"HTTP {status} on this URL while the host root answers {root}"
    if status == 405:
        return Build.URL_ACCESS, "HTTP 405 on GET"
    if status in (404, 410):
        return Build.URL_DEAD, f"HTTP {status} DEAD"
    if status and 500 <= status < 600:
        return None, f"HTTP {status} server error (transient?)"
    return Build.URL_LIVE, f"HTTP {status} unexpected"


def _record_link_failure(url: str, reason) -> None:
    """Append "<category> <host>" for the Actions log. Host only, strict charset.

    Categories: access, dead, live (rejections) and walled (passed because the
    checker, not the link, was refused). The driver prints them after the build
    so a runner-only bot wall is identifiable. Paths, queries and labels never
    leave this process.
    """
    target = os.environ.get("AIGREGATOR_LINK_FAILURES")
    if not target:
        return
    import urllib.parse
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return
    category = {Build.URL_ACCESS: "access", Build.URL_DEAD: "dead", "walled": "walled"}.get(reason, "live")
    if re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?", host):
        try:
            with open(target, "a", encoding="ascii") as out:
                out.write(f"{category} {host}\n")
        except OSError:
            pass


def validate_links_live(md_text: str, slug: str = "", *, reasons=None) -> list[str]:
    """Live HEAD/GET every non-bsky citation URL. Cached for 7 days to keep
    builds fast. Skipped entirely if AIGREGATOR_SKIP_LIVE_CHECKS=1.
    """
    if os.environ.get("AIGREGATOR_SKIP_LIVE_CHECKS"):
        return []

    LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
    targets: dict[str, str] = {}
    for m in LINK_RE.finditer(md_text):
        label, url = m.group(1), m.group(2)
        if "bsky.app/profile/" in url and "/post/" in url:
            continue  # handled by validate_bluesky_urls
        targets.setdefault(url, label)
    if not targets:
        return []

    cache_path = ROOT / ".link-check-cache.json"
    cache: dict[str, dict] = {}
    if cache_path.exists():
        try:
            import json as _json
            cache = _json.loads(cache_path.read_text())
        except Exception:
            cache = {}
    import time as _time
    now = _time.time()
    CACHE_TTL = 7 * 24 * 3600

    to_check: list[tuple[str, str]] = []
    issues: list[str] = []
    for url, label in targets.items():
        entry = cache.get(url)
        if entry and (now - entry.get("ts", 0)) < CACHE_TTL:
            msg = entry.get("issue")
            if msg and ("DEAD" in msg or "HALLUCINATED" in msg):
                issues.append(f"{slug}: {msg}: [{label}]({url})")
                _record_link_failure(url, Build.URL_LIVE)
                if reasons is not None:
                    reasons.add(Build.URL_LIVE)  # No fresh HTTP status for cached failures.
            continue
        to_check.append((url, label))

    if to_check:
        from concurrent.futures import ThreadPoolExecutor, as_completed
        with ThreadPoolExecutor(max_workers=8) as ex:
            futs = {ex.submit(_check_one_url, u, l): (u, l) for u, l in to_check}
            for fut in as_completed(futs):
                url, label = futs[fut]
                try:
                    reason, problem = fut.result()
                except Exception as e:
                    reason = Build.URL_LIVE
                    problem = f"check raised: {e}"
                cache[url] = {"ts": now, "issue": problem}
                if not problem:
                    continue
                if problem.startswith("transient:") or "server error" in problem:
                    continue
                issues.append(f"{slug}: {problem}: [{label}]({url})")
                _record_link_failure(url, reason or Build.URL_LIVE)
                if reasons is not None:
                    reasons.add(reason or Build.URL_LIVE)
        try:
            import json as _json
            cache_path.write_text(_json.dumps(cache, indent=2, sort_keys=True))
        except Exception:
            pass
    return issues


def validate_citation_urls(md_text: str, slug: str = "") -> list[str]:
    """Structural URL sanity check — catches hallucinated/malformed URLs
    before they ship. Does NOT do live HEAD requests (lychee handles that
    in CI). Returns a list of human-readable issue strings.

    Detects:
    - Repeated path segments: /r/LocalLLaMA/r/LocalLLaMA/  (the actual bug)
    - Mismatched subreddit + thread paths
    - Suspicious feed extensions on non-feed paths
    - Invalid URL structure (missing host, empty path with query, etc.)
    - Doubled scheme (https://https://...) and doubled slashes mid-path
    """
    from urllib.parse import urlparse

    issues: list[str] = []
    LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
    seen = set()

    for m in LINK_RE.finditer(md_text):
        label, url = m.group(1), m.group(2)
        if url in seen:
            continue
        seen.add(url)

        # Doubled scheme: https://https://example.com
        if re.search(r"https?://https?://", url):
            issues.append(f"{slug}: doubled scheme in [{label}]({url})")
            continue

        try:
            p = urlparse(url)
        except ValueError:
            issues.append(f"{slug}: unparseable URL [{label}]({url})")
            continue

        if not p.netloc:
            issues.append(f"{slug}: missing host in [{label}]({url})")
            continue

        # Doubled slashes in path (excluding the // after scheme)
        if "//" in p.path:
            issues.append(f"{slug}: doubled slash in path [{label}]({url})")
            continue

        # Repeated adjacent path segments — the LocalLLaMA bug.
        # /r/LocalLLaMA/r/LocalLLaMA/top/.rss -> ['r','LocalLLaMA','r','LocalLLaMA','top','.rss']
        segs = [s for s in p.path.split("/") if s]
        for i in range(len(segs) - 3):
            if segs[i] == segs[i + 2] and segs[i + 1] == segs[i + 3]:
                issues.append(
                    f"{slug}: repeated path segments '{segs[i]}/{segs[i+1]}' "
                    f"in [{label}]({url})"
                )
                break

        # Reddit-specific: thread URLs (/comments/<id>/) shouldn't end in .rss,
        # and subreddit listings (.rss) shouldn't have /comments/ in them.
        if "reddit.com" in p.netloc:
            has_comments = "/comments/" in p.path
            ends_rss = p.path.endswith(".rss")
            if has_comments and ends_rss:
                issues.append(
                    f"{slug}: reddit thread URL ends in .rss (likely hallucinated) "
                    f"[{label}]({url})"
                )

    return issues



def build_feeds(entries: list[dict]) -> None:
    """Generate RSS 2.0 feed.xml and Atom 1.0 atom.xml from digests."""
    from xml.sax.saxutils import escape as xml_escape

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    now_rfc822 = datetime.now(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S +0000")

    rss_items = []
    atom_entries = []
    for e in entries[:30]:
        slug, title, preview = e["slug"], e["title"], e["preview"]
        url = f"{SITE_URL}/digests/{slug}.html"
        # Use slug date as pub date (00:00 UTC of that day) — predictable, no clock drift
        try:
            pub_dt = datetime.strptime(slug, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            pub_dt = datetime.now(timezone.utc)
        pub_rfc822 = pub_dt.strftime("%a, %d %b %Y %H:%M:%S +0000")
        pub_iso = pub_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

        # Pull article HTML for full-content feed
        digest_path = DOCS_DIGESTS / f"{slug}.html"
        article_html = ""
        if digest_path.exists():
            m = re.search(r'(<article class="digest"[^>]*>.*?</article>)', digest_path.read_text(encoding="utf-8"), re.DOTALL)
            if m:
                article_html = m.group(1)

        rss_items.append(f"""    <item>
      <title>{xml_escape(title)}</title>
      <link>{url}</link>
      <guid isPermaLink="true">{url}</guid>
      <pubDate>{pub_rfc822}</pubDate>
      <description>{xml_escape(preview)}</description>
      <content:encoded><![CDATA[{article_html}]]></content:encoded>
    </item>""")

        atom_entries.append(f"""  <entry>
    <title>{xml_escape(title)}</title>
    <link href="{url}"/>
    <id>{url}</id>
    <updated>{pub_iso}</updated>
    <summary>{xml_escape(preview)}</summary>
    <content type="html"><![CDATA[{article_html}]]></content>
  </entry>""")

    rss = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/" xmlns:atom="http://www.w3.org/2005/Atom">
  <channel>
    <title>AIGREGATOR</title>
    <link>{SITE_URL}/</link>
    <atom:link href="{SITE_URL}/feed.xml" rel="self" type="application/rss+xml"/>
    <description>Daily AI signal, scored and cited.</description>
    <language>en-us</language>
    <lastBuildDate>{now_rfc822}</lastBuildDate>
{chr(10).join(rss_items)}
  </channel>
</rss>
"""

    atom = f"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>AIGREGATOR</title>
  <link href="{SITE_URL}/"/>
  <link rel="self" href="{SITE_URL}/atom.xml"/>
  <id>{SITE_URL}/</id>
  <updated>{now_iso}</updated>
  <subtitle>Daily AI signal, scored and cited.</subtitle>
{chr(10).join(atom_entries)}
</feed>
"""

    (DOCS_DIR / "feed.xml").write_text(rss, encoding="utf-8")
    (DOCS_DIR / "atom.xml").write_text(atom, encoding="utf-8")


def extract_digest_meta(text: str) -> dict:
    """Extract themes, top sources, and source diversity from a digest's markdown."""
    from collections import Counter
    from urllib.parse import urlparse

    # Themes from "🏷️ tag1, tag2, tag3" inline markers
    themes: Counter = Counter()
    for m in re.finditer(r"🏷️\s*([a-z0-9, \-]+?)(?=\s+\*\*|\s+_|\s*$)", text, re.MULTILINE):
        for t in re.split(r",\s*", m.group(1).strip()):
            t = t.strip()
            if t and len(t) < 30:
                themes[t] += 1

    # Source domains from markdown links. Dedup by URL first so an article
    # cited under multiple themes only counts once toward source dominance —
    # otherwise outlets that get cross-referenced (Bloomberg, Reuters, arXiv)
    # look more dominant than they are and trip the THIN SIGNAL badge.
    sources: Counter = Counter()
    seen_urls: set[str] = set()
    for m in re.finditer(r"\]\((https?://[^)]+)\)", text):
        url = m.group(1).strip()
        # Normalize trailing punctuation/fragments for dedup
        url_key = url.rstrip(".,);:").split("#")[0]
        if url_key in seen_urls:
            continue
        seen_urls.add(url_key)
        try:
            host = urlparse(url).netloc.lower().lstrip("www.")
            if host and "." in host:
                sources[host] += 1
        except ValueError:
            continue

    total_links = sum(sources.values())
    top_share = (sources.most_common(1)[0][1] / total_links * 100) if total_links else 0
    diversity_warn = top_share > 40 and total_links >= 5

    # Story titles from TL;DR (bold inside ordered list items at top)
    tldr = []
    ol_match = re.search(r"## ⚡ TL;DR\s*\n(.*?)(?=\n## )", text, re.DOTALL)
    if ol_match:
        for line in ol_match.group(1).split("\n"):
            tm = re.search(r"\*\*([^*]+)\*\*", line)
            if tm:
                tldr.append(tm.group(1).strip().rstrip("."))

    # Overall sentiment (first occurrence in the dashboard line)
    sentiment = 0.0
    sm = re.search(r"([+-][0-9]+\.[0-9]+)\s+sentiment", text)
    if sm:
        try:
            sentiment = float(sm.group(1))
        except ValueError:
            pass

    return {
        "themes": dict(themes.most_common(10)),
        "sources": dict(sources.most_common(10)),
        "top_source_share": round(top_share, 1),
        "diversity_warn": diversity_warn,
        "total_sources": len(sources),
        "total_links": total_links,
        "tldr": tldr,
        "sentiment": sentiment,
    }


def build_sitemap(entries: list[dict]) -> None:
    """Generate sitemap.xml + robots.txt."""
    from xml.sax.saxutils import escape as xml_escape
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    urls = [
        (f"{SITE_URL}/", today, "daily", "1.0"),
        (f"{SITE_URL}/archive.html", today, "daily", "0.8"),
        (f"{SITE_URL}/about.html", today, "monthly", "0.5"),
    ]
    for y in archive_older_years(entries):
        urls.append((f"{SITE_URL}/archive/{y}.html", today, "yearly", "0.5"))
    for e in entries:
        urls.append((f"{SITE_URL}/digests/{e['slug']}.html", e["slug"], "never", "0.7"))
    # Weekly roundups: derived from the source markdown so the sitemap cannot
    # list a page that was never rendered.
    weekly_slugs = sorted((p.stem for p in WEEKLY_DIR.glob("*.md")), reverse=True)
    if weekly_slugs:
        urls.append((f"{SITE_URL}/weekly/", today, "weekly", "0.8"))
    for ws in weekly_slugs:
        if (DOCS_WEEKLY / f"{ws}.html").exists():
            urls.append((f"{SITE_URL}/weekly/{ws}.html", today, "never", "0.7"))
    body = "\n".join(
        f"  <url><loc>{xml_escape(u)}</loc><lastmod>{lm}</lastmod>"
        f"<changefreq>{cf}</changefreq><priority>{pr}</priority></url>"
        for u, lm, cf, pr in urls
    )
    sitemap = f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
{body}
</urlset>
"""
    (DOCS_DIR / "sitemap.xml").write_text(sitemap, encoding="utf-8")
    (DOCS_DIR / "robots.txt").write_text(
        f"User-agent: *\nAllow: /\nSitemap: {SITE_URL}/sitemap.xml\n",
        encoding="utf-8",
    )

    # IndexNow ownership proof. Generated from the SAME constant the pinger
    # sends, imported rather than duplicated, so the key and the file it is
    # verified against structurally cannot drift apart.
    sys.path.insert(0, str(ROOT / "tools"))
    try:
        from indexnow_ping import INDEXNOW_KEY
    finally:
        sys.path.pop(0)
    (DOCS_DIR / f"{INDEXNOW_KEY}.txt").write_text(INDEXNOW_KEY, encoding="utf-8")
    print(f"built robots.txt + IndexNow key file {INDEXNOW_KEY}.txt")


def build_404() -> None:
    """Custom 404 in the AIgregator terminal aesthetic."""
    body = """
<article class="digest" style="text-align:center;">
<pre class="ascii" style="color:var(--magenta);text-shadow:0 0 8px var(--magenta);font-size:14px;line-height:1.2;">
  ╔══════════════════════════════════════╗
  ║   ERR 404 :: SIGNAL LOST             ║
  ║   PACKET NOT FOUND IN UPLINK QUEUE   ║
  ╚══════════════════════════════════════╝
</pre>
<p style="color:var(--amber);font-size:18px;margin-top:24px;">
&gt; traceroute target.unknown<br>
&gt; hop 01 ... <span style="color:var(--green)">aigregator.gw</span> ... 12ms<br>
&gt; hop 02 ... <span style="color:var(--green)">net.transit</span> ... 28ms<br>
&gt; hop 03 ... <span style="color:var(--cyan)">??.??.??.??</span> ... <span style="color:var(--red)">* * *</span><br>
&gt; hop 04 ... <span style="color:var(--red)">DESTINATION UNREACHABLE</span>
</p>
<p style="margin-top:24px;">
The transmission you requested either never existed or has decayed into the noise floor.
</p>
<p style="margin-top:16px;">
[ <a href="/">RETURN TO LATEST</a> ] &nbsp; [ <a href="/archive.html">BROWSE ARCHIVE</a> ]
</p>
</article>
"""
    page = html_shell(
        title="404",
        body=body,
        canonical_path="404.html",
        description="404 — packet not found in uplink queue.",
        noindex=True,
    )
    (DOCS_DIR / "404.html").write_text(page, encoding="utf-8")


def build_about(entries: list[dict]) -> None:
    # Sentiment sparkline — last 30 digests, oldest -> newest
    points = list(reversed(entries))[-30:]
    sparkline_svg = ""
    if points:
        W, H, PAD = 600, 80, 8
        n = len(points)
        x_step = (W - 2 * PAD) / max(1, n - 1) if n > 1 else 0
        # Sentiment range is -1..+1; clamp and map
        def y_for(s: float) -> float:
            s = max(-1.0, min(1.0, s))
            return H - PAD - ((s + 1.0) / 2.0) * (H - 2 * PAD)
        zero_y = y_for(0)
        coords = [(PAD + i * x_step, y_for(p["meta"]["sentiment"])) for i, p in enumerate(points)]
        line_path = " ".join(f"{'M' if i == 0 else 'L'}{x:.1f},{y:.1f}" for i, (x, y) in enumerate(coords))
        # Color dots by sentiment
        dots = "".join(
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="{("#00ff41" if p["meta"]["sentiment"] > 0.15 else "#ff2a2a" if p["meta"]["sentiment"] < -0.15 else "#ffb000")}">'
            f'<title>{p["slug"]}: {p["meta"]["sentiment"]:+.2f}</title></circle>'
            for (x, y), p in zip(coords, points)
        )
        first_label = points[0]["slug"]
        last_label = points[-1]["slug"]
        avg = sum(p["meta"]["sentiment"] for p in points) / len(points)
        sparkline_svg = f"""
<h3>SENTIMENT TREND ({len(points)}d)</h3>
<div class="sparkline-wrap">
<svg viewBox="0 0 {W} {H}" preserveAspectRatio="none" class="sparkline" aria-label="sentiment trend">
  <line x1="{PAD}" y1="{zero_y:.1f}" x2="{W-PAD}" y2="{zero_y:.1f}" stroke="#008f17" stroke-dasharray="3,3" stroke-width="1"/>
  <path d="{line_path}" fill="none" stroke="#00e0ff" stroke-width="2"/>
  {dots}
</svg>
<div class="sparkline-axis"><span>{first_label}</span><span>avg {avg:+.2f}</span><span>{last_label}</span></div>
</div>"""

    body = f"""
<article class="digest">
<h2>// ABOUT.TXT</h2>
<p><b>AIGREGATOR</b> is a daily AI news digest, scored and cited.
Generated each morning at 0700 Pacific by an autonomous Hermes agent.</p>
{sparkline_svg}
<h3>HOW IT WORKS</h3>
<ul>
<li>Agent scours primary lab blogs, reputable press, social signal, and arXiv every morning.</li>
<li>Scores are a ranking heuristic based on assigned source credibility and retained source domains, not a probability that a claim is true.</li>
<li>Social discussion stays in Discourse. Repository links discovered on r/BestGitHubRepos can appear in Cool Projects after an explicit AI-fit review, with the discussion attributed separately.</li>
<li>Reddit recommendations do not increase news corroboration counts. Multiple domains alone do not prove independent confirmation or that a summary is accurate.</li>
</ul>

<h3>SCORING KEY</h3>
<ul>
<li>Base: <code>{scoring.BASE_WEIGHT} × credibility</code>, using an assigned credibility weight from 1 to 5.</li>
<li>Add {scoring.CORROBORATION_BONUS} per additional retained source domain in a cluster.</li>
<li>Add {scoring.WIRE_SEARCH_BONUS} for a Reuters, AP, Bloomberg or WSJ canonical item discovered through wire search.</li>
<li>Subtract {scoring.UNDATED_PENALTY} for an undated single-source cluster, with a floor of zero.</li>
<li>Discrete repositories and models use the base score only. There is no eight-point ceiling.</li>
</ul>

<h3>TAGS</h3>
<ul>
<li>FIRE: two or more retained source domains in a cluster, not proof of independent confirmation</li>
<li>SEEDLING: open-source or non-frontier-lab item</li>
</ul>

<h3>AGENTS &amp; FEEDS</h3>
<p>AIgregator is built to be read by people and by agents. Start with
<a href="llms.txt">llms.txt</a>.</p>
<ul>
<li><a href="feed.json">feed.json</a>: one item per story, last 7 editions, with our summary, section, themes, score and the original source URLs (JSON Feed 1.1)</li>
<li><a href="feed.xml">RSS</a> / <a href="atom.xml">Atom</a>: one item per daily edition, full text, last 30 editions</li>
<li><a href="weekly/feed.xml">Weekly roundup RSS</a> and <a href="archive.json">archive.json</a></li>
</ul>
<p>A new edition publishes around 14:00 UTC. Fetch once a day after that, with conditional requests. Cite the original source for facts; cite AIgregator for our summaries and selection.</p>

<h3>LICENSE</h3>
<p>AIgregator's headlines, summaries, scores and editorial organization are licensed under
<a href="https://creativecommons.org/licenses/by/4.0/" rel="license">CC BY 4.0</a>.
Credit "AIgregator (aigregator.news)" and link to the edition or story.
Linked articles belong to their publishers and are not covered by this license; read and cite them at the source.
Prediction-market data is from Polymarket and remains subject to its terms.
Summaries are machine-assisted and curated, and may contain errors. The linked source is authoritative.
Site code is MIT-licensed.</p>

<h3>COLOPHON</h3>
<p>Built with Python, markdown, and questionable aesthetic decisions.
Source: <a href="https://github.com/brianbaldock/AIgregator">github.com/brianbaldock/AIgregator</a></p>
</article>
"""
    page = html_shell(
        title="about",
        body=body,
        canonical_path="about.html",
        description="About AIgregator: how the daily AI digest is generated, scored, and cited.",
        extra_head=_site_ld([
            {
                "@context": "https://schema.org",
                "@type": "AboutPage",
                "url": f"{SITE_URL}/about.html",
                "name": "About AIgregator",
                "isPartOf": {"@id": f"{SITE_URL}/#website"},
            }
        ]),
    )
    (DOCS_DIR / "about.html").write_text(page, encoding="utf-8")


def build_pwa() -> None:
    """Generate manifest.webmanifest + service worker for PWA install + offline."""
    import json as _json
    import subprocess as _sp

    # Cache version: short git SHA when available, timestamp fallback.
    # Bumping this on every meaningful change forces browsers to fetch fresh
    # assets — without it the service worker happily serves yesterday's CSS/JS
    # until users hard-reload (which is exactly the bug we hit on the
    # tron/matrix/canadian theme rollout).
    try:
        cache_version = _sp.check_output(
            ["git", "rev-parse", "--short=10", "HEAD"],
            cwd=str(ROOT), stderr=_sp.DEVNULL,
        ).decode().strip() or "dev"
    except Exception:
        cache_version = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    manifest = {
        "name": "AIgregator",
        "short_name": "AIgregator",
        "description": "Daily AI news digest, scored and cited.",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "background_color": "#000000",
        "theme_color": "#000000",
        "icons": [
            {"src": "assets/aigregator-logo.png", "sizes": "192x192", "type": "image/png"},
            {"src": "assets/aigregator-logo.png", "sizes": "512x512", "type": "image/png"},
        ],
    }
    (DOCS_DIR / "manifest.webmanifest").write_text(_json.dumps(manifest, indent=2), encoding="utf-8")

    # Tiny service worker: cache-first for chrome, network-first for HTML
    sw = """// AIgregator service worker — minimal cache-first for assets, network-first for HTML
const CACHE = "aigregator-__CACHE_VERSION__";
const ASSETS = [
  "./",
  "./index.html",
  "./archive.html",
  "./about.html",
  "./assets/base.css",
  "./assets/themes.css",
  "./assets/terminal.css",
  "./assets/app.js",
  "./assets/aigregator-logo.png",
];

self.addEventListener("install", e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(ASSETS).catch(() => {})));
  self.skipWaiting();
});

self.addEventListener("activate", e => {
  e.waitUntil(
    caches.keys().then(keys =>
      Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener("fetch", e => {
  const req = e.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  // Network-first for HTML so users see fresh digests
  if (req.headers.get("accept")?.includes("text/html")) {
    e.respondWith(
      fetch(req).then(r => {
        const copy = r.clone();
        caches.open(CACHE).then(c => c.put(req, copy));
        return r;
      }).catch(() => caches.match(req).then(c => c || caches.match("./index.html")))
    );
    return;
  }
  // Cache-first for everything else
  e.respondWith(
    caches.match(req).then(c => c || fetch(req).then(r => {
      const copy = r.clone();
      if (r.ok) caches.open(CACHE).then(c => c.put(req, copy));
      return r;
    }))
  );
});
"""
    (DOCS_DIR / "sw.js").write_text(sw.replace("__CACHE_VERSION__", cache_version), encoding="utf-8")


def build_weekly() -> list[dict]:
    """Render weekly roundup pages from weekly/*.md.

    Each file is named YYYY-Www.md (ISO week). Produces:
      - docs/weekly/<slug>.html for every roundup
      - docs/weekly/index.html  archive listing of all roundups
      - docs/weekly/feed.xml    RSS for roundups
    Returns list of entries: [{slug, title, subtitle, read_min, week_label}, ...]
    """
    if not WEEKLY_DIR.exists():
        return []
    DOCS_WEEKLY.mkdir(parents=True, exist_ok=True)

    # Copy theme banner logos for weekly pages
    weekly_logo_src = ROOT / "docs" / "assets" / "themes" / "weekly"
    # (Already in docs/assets/themes/weekly/ — no copy needed; they're served as-is.)

    entries: list[dict] = []
    for md in sorted(WEEKLY_DIR.glob("*.md"), reverse=True):
        slug = md.stem  # e.g. 2026-W21
        text = md.read_text(encoding="utf-8")
        # Title from H1
        h1 = re.search(r"^#\s+(.+)$", text, re.MULTILINE)
        title = h1.group(1).strip() if h1 else slug
        # Subtitle = first italic _..._ block after title
        sub_match = re.search(r"^_(.+?)_\s*$", text, re.MULTILINE)
        subtitle = sub_match.group(1).strip() if sub_match else ""
        # Week label for archive: "Week 21, 2026"
        wm = re.match(r"(\d{4})-W(\d{2})", slug)
        week_label = f"Week {int(wm.group(2))}, {wm.group(1)}" if wm else slug

        html_body = render_digest_md(text, slug=slug)
        read_min = max(1, len(text.split()) // 200)

        # Social card: the 1200x630 weekly card, NOT the square banner PNG.
        # The banner still renders in-page (per-theme swap handled in app.js);
        # a 1:1 1.5MB image as og:image crops or letterboxes on every platform.
        og_img = "assets/og-cover-weekly.jpg"
        body = f"""
<article class="digest weekly-roundup">
{html_body}
</article>
<p style="margin-top:32px;text-align:center;">
[ <a href="./">ALL ROUNDUPS</a> ] &nbsp; [ <a href="../">LATEST DAILY</a> ]
</p>
"""
        import json as _wld
        week_ld = _wld.dumps({
            "@context": "https://schema.org",
            "@type": "NewsArticle",
            "headline": title,
            "description": subtitle or f"AI Weekly Roundup for {week_label}",
            "author": {"@type": "Person", "name": "Brian Baldock + Hermes (autonomous agent)"},
            "publisher": {
                "@type": "Organization",
                "name": "AIGREGATOR",
                "logo": {"@type": "ImageObject", "url": f"{SITE_URL}/assets/aigregator-logo.png"},
            },
            "url": f"{SITE_URL}/weekly/{slug}.html",
        })
        page = html_shell(
            title=title,
            body=body,
            page_class="weekly-page",
            depth=1,
            description=subtitle or f"AI Weekly Roundup for {week_label}",
            canonical_path=f"weekly/{slug}.html",
            og_image=og_img,
            og_type="article",
            extra_head='<meta name="aig:page-type" content="weekly">'
                       f'<script type="application/ld+json">{week_ld}</script>',
        )
        (DOCS_WEEKLY / f"{slug}.html").write_text(page, encoding="utf-8")
        entries.append({
            "slug": slug,
            "title": title,
            "subtitle": subtitle,
            "read_min": read_min,
            "week_label": week_label,
        })

    # Latest roundup also written as index.html (in docs/weekly/)
    if entries:
        latest = entries[0]
        latest_md = (WEEKLY_DIR / f"{latest['slug']}.md").read_text(encoding="utf-8")
        latest_html = render_digest_md(latest_md, slug=latest["slug"])
        # Build the archive listing below the latest roundup
        rows = "\n".join(
            f'<li><a href="{e["slug"]}.html"><b>{e["week_label"]}</b> :: {e["title"].split("::",1)[-1].strip()}</a>'
            f' <span class="archive-meta">📖 {e["read_min"]}m</span></li>'
            for e in entries
        )
        idx_body = f"""
<article class="digest weekly-roundup">
{latest_html}
</article>

<section class="weekly-archive" style="margin-top:48px;">
  <h2 style="font-family:'VT323',monospace;color:var(--amber);font-size:24px;">// ROUNDUP.ARCHIVE</h2>
  <ul style="list-style:none;padding-left:0;">
{rows}
  </ul>
</section>
"""
        idx_page = html_shell(
            title="ai weekly roundup",
            body=idx_body,
            page_class="weekly-page",
            depth=1,
            description="Weekly roundup of the most important AI news and social threads. Compiled every Sunday.",
            canonical_path="weekly/",
            og_image="assets/og-cover-weekly.jpg",
            extra_head='<meta name="aig:page-type" content="weekly">\n' + _site_ld(),
        )
        (DOCS_WEEKLY / "index.html").write_text(idx_page, encoding="utf-8")

        # RSS feed for weekly
        from xml.sax.saxutils import escape as xml_escape
        items_xml = []
        for e in entries[:20]:
            link = f"{SITE_URL}/weekly/{e['slug']}.html"
            items_xml.append(
                f"<item><title>{xml_escape(e['title'])}</title>"
                f"<link>{link}</link><guid>{link}</guid>"
                f"<description>{xml_escape(e['subtitle'])}</description></item>"
            )
        feed = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
<title>AIgregator :: Weekly Roundup</title>
<link>{SITE_URL}/weekly/</link>
<description>Weekly AI news and social-thread roundup.</description>
{chr(10).join(items_xml)}
</channel></rss>
"""
        (DOCS_WEEKLY / "feed.xml").write_text(feed, encoding="utf-8")

    print(f"built {len(entries)} weekly roundup page(s)")
    return entries


@contextmanager
def _component(component):
    # Explicit URL rejections use SystemExit and bypass this fallback.
    try:
        yield
    except (UnicodeError, OSError, ImportError):
        raise  # The entry point has more specific codes for these.
    except Exception:
        if os.environ.get('AIGREGATOR_GATE_CODES') != '1':
            raise
        raise SystemExit(component) from None


def main() -> int:
    DOCS_DIR.mkdir(exist_ok=True)
    (DOCS_DIR / "assets").mkdir(exist_ok=True)
    for src, dst in CSS_FILES + JS_FILES:
        if src.exists():
            shutil.copy2(src, dst)
    # Ensure no Jekyll
    (DOCS_DIR / ".nojekyll").touch()

    with _component(Build.DIGESTS):
        entries = build_digest_pages()
    with _component(Build.SITE):
        build_bbs_manifest(entries)
        build_index(entries)
        build_archive(entries)
        build_about(entries)
        build_404()
    with _component(Build.FEEDS):
        build_feeds(entries)
        import agent_feeds
        n_items = agent_feeds.build_json_feed(DIGESTS_DIR, DOCS_DIR / "feed.json", SITE_URL)
        (DOCS_DIR / "llms.txt").write_text(agent_feeds.llms_txt(SITE_URL), encoding="utf-8")
        print(f"built feed.json ({n_items} stories) + llms.txt")
    with _component(Build.WEEKLY):
        weekly_entries = build_weekly()
    with _component(Build.METADATA):
        build_sitemap(entries)
        build_pwa()
    print(f"built {len(entries)} digest page(s) + {len(weekly_entries)} weekly + feeds + sitemap + 404 + pwa")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (UnicodeError, OSError, ImportError) as exc:
        if os.environ.get('AIGREGATOR_GATE_CODES') != '1':
            raise
        if isinstance(exc, UnicodeError):
            sys.exit(Build.ENCODING)
        sys.exit(Build.IO if isinstance(exc, OSError) else Build.DEPENDENCY)
