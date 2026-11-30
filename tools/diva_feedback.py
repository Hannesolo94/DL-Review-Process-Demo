"""Read a Diva page's review back as rows for the brief (Nov 30 2026).

Dillon's calls on a Diva page go INTO THE BRIEF for the team (Hannes + Dillon, Nov 30), never back to an agent for
new mockups. This prints them as plain rows Ahri can paste or parse.

  python3 -I tools/diva_feedback.py <diva token>                 markdown, one block per idea
  python3 -I tools/diva_feedback.py <diva token> --json          one JSON row per verdict / note
  python3 -I tools/diva_feedback.py <diva slug> [--json]         by slug (needs the CRAFT .dsn to find the token)
  --who Dillon                                                   only that reviewer's rows

Reads through the same public RPCs the page uses (get_brief, get_notes with the page's token): read-only, no
database password needed when given a token. Row fields: idea_id, idea (title), napkin, reviewer, kind
(verdict | note | done), verdict (approved | killed), mock (label, e.g. "Ad set 1 · A"), where ("pin 42%,61%",
"at 0:12", "on the idea"), text, images (count of attached images), link, at (timestamp).
"""
import argparse
import json
import pathlib
import sys
import urllib.request

URL = 'https://owxhmgqpcpkyiybsxipl.supabase.co'
KEY = 'sb_publishable_h21XYNmQH0cXuGRp3yc1jQ_DjslVfPG'   # the publishable key the pages ship with; RLS + token RPCs guard it
ROOT = pathlib.Path(__file__).resolve().parent.parent


def rpc(fn, body):
    r = urllib.request.Request(URL + '/rest/v1/rpc/' + fn, data=json.dumps(body).encode(), method='POST',
                               headers={'apikey': KEY, 'Authorization': 'Bearer ' + KEY, 'Content-Type': 'application/json'})
    with urllib.request.urlopen(r, timeout=30) as f:
        t = f.read()
    return json.loads(t) if t else None


def token_for(ref):
    if not ref.startswith(('DIVA-', 'CRAFTTEST-')):
        return ref
    import psycopg
    for p in (ROOT / '.dsn', pathlib.Path('/srv/D/review-canvas/.dsn')):
        if p.exists():
            with psycopg.connect(p.read_text().strip()) as c:
                r = c.execute('select creator_token from public.briefs where slug = %s', (ref,)).fetchone()
            if r:
                return r[0]
    sys.exit(f'no Diva page with slug {ref!r}')


def mmss(t):
    return f'{int(t // 60)}:{int(t % 60):02d}'


def n_imgs(v):
    if not v:
        return 0
    if v.startswith('['):
        try:
            return len(json.loads(v))
        except ValueError:
            return 1
    return 1


def rows_for(ref, who=None):
    tok = token_for(ref)
    b = rpc('get_brief', {'p_token': tok})
    if not b or (b.get('data') or {}).get('kind') != 'diva':
        sys.exit('not a Diva page link')
    d, rnd = b['data'], b.get('round') or 1
    ideas = {i['id']: i for i in d.get('ideas') or []}
    mocks = {m['id']: (i['id'], m) for i in ideas.values() for m in i.get('mocks') or []}
    out = []
    for n in rpc('get_notes', {'p_token': tok}) or []:
        if n.get('round') != rnd or (who and (n.get('author') or '').strip().lower() != who.lower()):
            continue
        aid = n.get('asset_id')
        iid, m = mocks.get(aid, (aid, None))
        idea = ideas.get(iid)
        if n['kind'] == 'done':
            out.append(dict(idea_id=None, idea=None, napkin=None, reviewer=n['author'], kind='done', at=n['created_at']))
            continue
        where = (f'at {mmss(n["t"])}' if n.get('t') is not None else
                 f'pin {round(n["x"])}%,{round(n["y"])}%' if n.get('x') is not None else
                 'on the mockup' if m else 'on the idea' if idea else 'general')
        out.append(dict(idea_id=iid if idea else None, idea=idea and idea['title'], napkin=idea and idea['napkin'],
                        reviewer=n['author'], kind=n['kind'], verdict=n.get('state') if n['kind'] == 'verdict' else None,
                        mock=m and m['label'], where=None if n['kind'] == 'verdict' else where, text=n.get('body') or '',
                        images=n_imgs(n.get('img')), link=n.get('link'), at=n['created_at']))
    order = {k: i for i, k in enumerate(ideas)}
    out.sort(key=lambda r: (order.get(r['idea_id'], 999), r['kind'] != 'verdict', r['at']))
    return b, d, ideas, out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('ref')
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--who')
    a = ap.parse_args()
    b, d, ideas, rows = rows_for(a.ref, a.who)
    if a.json:
        for r in rows:
            print(json.dumps(r, ensure_ascii=False))
        return 0
    done = [r['reviewer'] for r in rows if r['kind'] == 'done']
    print(f'# Diva review: {d.get("title") or b["title"]} ({b["slug"]})')
    print(f'Finished: {", ".join(done) if done else "nobody has pressed Done yet"}\n')
    for n, (iid, i) in enumerate(ideas.items(), 1):
        rs = [r for r in rows if r['idea_id'] == iid]
        vs = [r for r in rs if r['kind'] == 'verdict']
        call = ', '.join(f'{r["reviewer"]} {r["verdict"].upper()}' for r in vs) or 'no call yet'
        print(f'## {n}. {i["title"]}: {call}\n"{i["napkin"]}"')
        for r in (r for r in rs if r['kind'] == 'note'):
            bits = [r['mock'], r['where']] if r['mock'] else [r['where']]
            extra = (f' [{r["images"]} image(s) attached]' if r['images'] else '') + (f' [link: {r["link"]}]' if r['link'] else '')
            print(f'- {r["reviewer"]} ({", ".join(x for x in bits if x)}): {r["text"]}{extra}')
        print()
    gen = [r for r in rows if r['kind'] == 'note' and r['idea_id'] is None]
    if gen:
        print('## Anything else')
        for r in gen:
            print(f'- {r["reviewer"]}: {r["text"]}' + (f' [{r["images"]} image(s)]' if r['images'] else ''))
    return 0


if __name__ == '__main__':
    sys.exit(main())
