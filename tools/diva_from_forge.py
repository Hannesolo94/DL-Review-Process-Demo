"""FORGE board -> Diva page (Nov 30 2026, Hannes + Dillon call).

A Diva page is CRAFT for idea mockups, between Hannes and Dillon only: per idea the title, ONE napkin line (<= 15 words,
the idea in sticky-note size) and its mockups. Approve / Kill, pinned notes, video timestamps, Done. No hypothesis,
no why/how, no data, no copy, no testing line, no links. It lives in CRAFT's own tables: one `briefs` row with
brand 'DIVA' and data.kind = 'diva', opened with diva.html?b=<creator_token>. Dillon's calls land in `notes` like
every CRAFT review; tools/diva_feedback.py reads them back as rows for the brief.

  python3 -I tools/diva_from_forge.py <board slug or token>                 dry run: build, check, print the page
  python3 -I tools/diva_from_forge.py <board> --draft-napkins               write a starter napkin file to edit
  python3 -I tools/diva_from_forge.py <board> --publish [--test]            create or refresh the Diva row, print the link

Options: --napkins FILE (default /srv/D/IdeaMachine/diva/<board slug>.napkins.json), --slug, --title,
--include-blocked (blocked cards are left off by default), --json (print the data).

Napkin file (kept OUT of the public repo): {"<idea id>": {"title": "short title", "napkin": "the line"}, ...}.
Every idea that goes on the page needs a napkin line; the converter never invents one and refuses lines over 15 words.

What goes on the page: only the card's role "execution" mocks (the designed V1 mockups). Source-ad references, real
photos, buyer-call cards (no mockup) and blocked cards stay on FORGE. Mock ids are <idea id>_<first 10 of the Drive id>,
so a later refresh (new mock added, order changed) never moves Dillon's pins onto another mockup.

--test publishes as CRAFTTEST-<slug>: the CRAFT autopilot skips CRAFTTEST slugs, and nothing posts to Slack unless a
reviewer who is not muted presses Done (test as "Hannes ..." names, which the notify triggers mute).
Publishing writes only the one briefs row it owns (insert, or update of `data`/`title` on the same slug, keeping its
tokens and notes). It reads the FORGE board and never writes to it. Read-only toward Slack, Notion and Meta.
"""
import argparse
import datetime as dt
import json
import pathlib
import re
import sys
import urllib.request

import psycopg

ROOT = pathlib.Path(__file__).resolve().parent.parent
MAIN = pathlib.Path('/srv/D/review-canvas')          # the main checkout holds .dsn; a worktree has none
NAPKIN_DIR = pathlib.Path('/srv/D/IdeaMachine/diva')
BACKUP = MAIN / 'backups' / 'diva'
PAGE = 'https://hannesolo94.github.io/DL-Review-Process-Demo/diva.html?b='
MAX_WORDS = 15
BRAND_NAMES = {'CTF': 'Carry The Fire', 'PLT': 'PLTDaddy', 'ATP': 'American Trigger Pullers', 'TL': 'Threat Llama',
               'GU': 'Goons Up', 'OTX': 'On The X', 'BRT': 'BRT'}


def dsn():
    for p in (ROOT / '.dsn', MAIN / '.dsn'):
        if p.exists():
            return p.read_text().strip()
    sys.exit('no .dsn found (looked in the repo and /srv/D/review-canvas)')


def load_board(c, ref):
    row = c.execute("select slug, title, data, creator_token from public.briefs where (slug = %s or creator_token = %s)"
                    " and brand = 'FG'", (ref, ref)).fetchone()
    if not row:
        sys.exit(f'no FORGE board with slug or token {ref!r}')
    return row


def words(s):
    return len(re.findall(r"[A-Za-z0-9][\w'’-]*", s or ''))


def drive_id(item):
    if item.get('catalog_id') and re.fullmatch(r'[\w-]{20,}', item['catalog_id']):
        return item['catalog_id']
    m = re.search(r'/d/([\w-]{20,})', item.get('drive') or '') or re.search(r'[?&]id=([\w-]{20,})', item.get('drive') or '')
    return m.group(1) if m else None


def mock_label(ad, k):
    """'MOCK AS1 A: tee + hoodie ...' -> 'Ad set 1 · A'; 'MOCK B: ...' -> 'Mockup B'. File names never reach the page."""
    m = re.match(r'\s*MOCK\s+(?:AS\s*(\d+)\s+)?([A-Z])\b', ad.get('label') or '')
    if m and m.group(1):
        return f'Ad set {m.group(1)} · {m.group(2)}'
    if m:
        return f'Mockup {m.group(2)}'
    return f'Mockup {k}'


def blocked(idea):
    return str(idea.get('status', '')).lower().startswith('blocked') or str(idea.get('title', '')).upper().startswith('BLOCKED')


def build(board_slug, board, napkins, include_blocked=False):
    """-> (ideas, left_off, problems)"""
    ideas, left, probs = [], [], []
    order = [i for s in board.get('sections') or [] for i in (s.get('ids') or ([s['id']] if s.get('id') else []))]
    by_id = {i['id']: i for i in board.get('ideas') or []}
    order += [i for i in by_id if i not in order]
    for iid in order:
        idea = by_id.get(iid)
        if not idea:
            continue
        mocks = []
        for k, ad in enumerate((idea.get('mock') or {}).get('ads') or [], 1):
            item = ad.get('item') or {}
            if (ad.get('role') or item.get('role')) != 'execution':
                continue
            d = drive_id(item)
            if not d and not item.get('src'):
                probs.append(f'{iid}: mock {ad.get("label")!r} has no Drive id or src')
                continue
            kind = 'video' if item.get('kind') == 'video' else 'image'
            m = {'id': f'{iid}_{(d or re.sub(r"[^A-Za-z0-9]", "", item["src"])[-10:])[:10]}', 'kind': kind,
                 'label': mock_label(ad, len(mocks) + 1), 'ratio': item.get('ratio') or ''}
            if d:
                m['drive'] = d
            else:
                m['src'] = item['src']
            mocks.append(m)
        if not mocks:
            left.append((iid, idea.get('title', ''), 'no mockup (nothing to judge)'))
            continue
        if blocked(idea) and not include_blocked:
            left.append((iid, idea.get('title', ''), 'blocked: ' + str(idea.get('status', ''))[:80]))
            continue
        nap = napkins.get(iid) or {}
        title = (nap.get('title') or idea.get('title') or '').strip()
        line = (nap.get('napkin') or '').strip()
        if not line:
            probs.append(f'{iid}: no napkin line in the napkin file')
        elif words(line) > MAX_WORDS:
            probs.append(f'{iid}: napkin line is {words(line)} words (max {MAX_WORDS}): {line!r}')
        ids = [m['id'] for m in mocks]
        if len(set(ids)) != len(ids):
            probs.append(f'{iid}: two mocks share one id {ids}')
        ideas.append({'id': iid, 'title': title, 'napkin': line, 'brand': idea.get('brand', ''), 'mocks': mocks,
                      'forge': {'board': board_slug, 'title': idea.get('title', '')}})
    extra = set(napkins) - {i['id'] for i in ideas} - {'_note'}
    for x in sorted(extra):
        if x in by_id:
            continue
        probs.append(f'napkin file names {x!r}, which is not on the board')
    if not ideas:
        probs.append('no idea on the board has a mockup')
    return ideas, left, probs


def check_media(ideas):
    """every mockup answers as an image the way the page loads it (lh3, first account; Drive video ids answer on /preview)"""
    bad = []
    for i in ideas:
        for m in i['mocks']:
            if not m.get('drive'):
                continue
            url = (f'https://lh3.googleusercontent.com/d/{m["drive"]}=w400' if m['kind'] == 'image'
                   else f'https://drive.google.com/file/d/{m["drive"]}/preview')
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'}), timeout=40) as r:
                    ct, n = r.headers.get('Content-Type', ''), len(r.read())
                if m['kind'] == 'image' and (not ct.startswith('image/') or n < 5000):
                    bad.append(f'{m["id"]}: {ct} {n} bytes')
            except Exception as e:
                bad.append(f'{m["id"]}: {e}')
    return bad


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('board')
    ap.add_argument('--napkins')
    ap.add_argument('--slug')
    ap.add_argument('--title')
    ap.add_argument('--include-blocked', action='store_true')
    ap.add_argument('--draft-napkins', action='store_true')
    ap.add_argument('--publish', action='store_true')
    ap.add_argument('--test', action='store_true', help='publish as CRAFTTEST-<slug>')
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--no-media-check', action='store_true')
    a = ap.parse_args()

    with psycopg.connect(dsn()) as c:
        bslug, btitle, board, _ = load_board(c, a.board)
    nfile = pathlib.Path(a.napkins) if a.napkins else NAPKIN_DIR / f'{bslug}.napkins.json'

    if a.draft_napkins:
        if nfile.exists():
            sys.exit(f'{nfile} exists, edit it (never overwritten)')
        start = {'_note': f'Napkin lines for {bslug}: the idea in sticky-note size, <= {MAX_WORDS} words, the line + the visual. '
                          'Starters below are the FORGE How bullets: rewrite every one.'}
        for i in board.get('ideas') or []:
            first = (i.get('how') or '').split('\n')[0].lstrip('• ').strip()
            start[i['id']] = {'title': i.get('title', ''), 'napkin': '', 'starter': first}
        nfile.parent.mkdir(parents=True, exist_ok=True)
        nfile.write_text(json.dumps(start, indent=1, ensure_ascii=False) + '\n')
        print(f'wrote {nfile}')
        return 0

    napkins = json.loads(nfile.read_text()) if nfile.exists() else {}
    if not napkins:
        print(f'no napkin file at {nfile}; run with --draft-napkins first', file=sys.stderr)
    ideas, left, probs = build(bslug, board, napkins, a.include_blocked)
    if not a.no_media_check:
        probs += [f'media: {x}' for x in check_media(ideas)]

    brand = sorted({i['brand'] for i in ideas if i['brand']})
    slug = a.slug or 'DIVA-' + re.sub(r'^FORGE-', '', bslug)
    if a.test and not slug.startswith('CRAFTTEST-'):
        slug = 'CRAFTTEST-' + slug
    week = board.get('week') or ''
    try:
        wk = dt.date.fromisoformat(week).strftime('%b %-d')
    except ValueError:
        wk = week
    title = a.title or (' '.join(brand) + ' ideas' + (f', week of {wk}' if wk else ''))
    data = {'kind': 'diva', 'title': title, 'brand_code': ' '.join(brand),
            'brand_name': ' · '.join(BRAND_NAMES.get(b, b) for b in brand),
            'source': {'forge': bslug, 'built': dt.datetime.now().isoformat(timespec='seconds')},
            'ideas': ideas}

    print(f'{bslug} -> {slug}: {len(ideas)} ideas, {sum(len(i["mocks"]) for i in ideas)} mockups')
    for n, i in enumerate(ideas, 1):
        print(f'  {n:>2}. {i["title"]}  [{len(i["mocks"])} mocks]\n      "{i["napkin"]}" ({words(i["napkin"])} words)')
    for iid, t, why in left:
        print(f'  left off: {iid} {t[:60]} ({why})')
    if a.json:
        print(json.dumps(data, indent=1, ensure_ascii=False))
    if probs:
        print('\nPROBLEMS:\n  ' + '\n  '.join(probs))
        return 1
    if not a.publish:
        print('\ndry run ok (add --publish to write the page)')
        return 0

    with psycopg.connect(dsn()) as c:
        old = c.execute("select id, creator_token, data, brand from public.briefs where slug = %s", (slug,)).fetchone()
        if old and (old[3] != 'DIVA' or (old[2] or {}).get('kind') != 'diva'):
            sys.exit(f'{slug} exists and is not a Diva page; refusing to touch it')
        if old:
            BACKUP.mkdir(parents=True, exist_ok=True)
            bk = BACKUP / f'{slug}_{dt.datetime.now():%Y%m%d_%H%M%S}.json'
            bk.write_text(json.dumps(old[2], indent=1, ensure_ascii=False))
            c.execute("update public.briefs set data = %s, title = %s, updated_at = now() where id = %s",
                      (json.dumps(data), title, old[0]))
            token = old[1]
            print(f'updated {slug} (old data backed up to {bk})')
        else:
            token = c.execute("insert into public.briefs (slug, brand, title, round, data) values (%s, 'DIVA', %s, 1, %s)"
                              " returning creator_token", (slug, title, json.dumps(data))).fetchone()[0]
            print(f'created {slug}')
        c.commit()
    print(PAGE + token)
    return 0


if __name__ == '__main__':
    sys.exit(main())
