"""Nightly refresh for the iPage Finder.

Reads the public iPage space (no login needed), lists every PDF and video attached
to its pages, and rewrites data.json. If anything looks wrong (iPage unreachable,
far fewer documents than last time) it stops without touching data.json, so the
Finder keeps working on yesterday's catalogue.
"""
import json, re, sys, time, urllib.parse, urllib.request
from datetime import datetime, timezone

SITE = 'https://xerox-ipages.atlassian.net/wiki'
SPACE = 'EP'
HOME = '455049316'           # "Welcome to Xerox iPage!" - only pages under it are listed
KEEP = ('.pdf', '.mp4', '.mov')
MIN_SHARE = 0.8              # refuse to publish if the count drops below 80% of the last run


# ---------- reading iPage ----------
def get(path):
    url = path if path.startswith('http') else SITE + path
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers={'Accept': 'application/json', 'User-Agent': 'iPage-Finder-refresh'})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except Exception as e:
            if attempt == 3:
                raise
            time.sleep(3 * (attempt + 1))


def paged(path):
    while path:
        j = get(path)
        yield from j.get('results', [])
        nxt = j.get('_links', {}).get('next')
        path = nxt if nxt else None


def fetch():
    pages = {}
    for p in paged(f'/rest/api/content?spaceKey={SPACE}&type=page&limit=100&expand=ancestors'):
        anc = [a['id'] for a in p.get('ancestors', [])]
        pages[p['id']] = dict(title=p['title'], parent=anc[-1] if anc else None, anc=anc)
    atts = []
    for pid in pages:
        for a in paged(f'/rest/api/content/{pid}/child/attachment?limit=200'):
            name = a['title']
            if name.lower().endswith(KEEP):
                atts.append((pid, name, a.get('extensions', {}).get('fileSize'), a.get('_links', {}).get('download')))
    return pages, atts


# ---------- classifying (same rules as the catalogue) ----------
def page_kind(t):
    tl = t.lower()
    if re.search(r'test|duplicate of|copy of|review version|template|\(template\)', tl):
        return 'Test / Template / Duplicate'
    if 'bulletins' in tl and re.search(r'\d{4} bulletins|prior to 2012', tl):
        return 'Bulletin Archive'
    if tl.startswith('videos -') or 'videos' in tl:
        return 'Videos'
    if 'checklist files' in tl:
        return 'Checklist Files'
    if 'customer page' in tl or 'customized kiosk' in tl:
        return 'Special Customer'
    if re.match(r'^[0-9A-Z]{2,4}[ /]', t) or re.match(r'^\d{3}[KN]\d{5}', t):
        return 'Product / Accessory'
    return 'General / Reference'


def page_codes(t):
    head = t.split(' - ')[0]
    return ' '.join(dict.fromkeys(re.findall(r'\b(?:[0-9A-Z]{3}|\d{3}[KN]\d{5})\b', head)))


RULES = [
    ('Bulletin', r'^(video )?bulletin \d'),
    ('Configuration Sheet', r'configuration sheet|config(uration)? layout'),
    ('Docking & Connection Guide', r'docking and connection guide|configuration and connection diagram|docking connections'),
    ('Carrier Manual', r'carrier (procedures )?manual'),
    ('Installation Instructions', r'installation instructions|install instructions|installation guide|install guide|installation and (removal|relocation) guide'),
    ('Checklist', r'checklist'),
    ('Wordless Instructions', r'wordless'),
    ('Launch Memo', r'launch memo|memo'),
    ('Install / Deservice Matrix', r'install( and |\s*[-_]?\s*)deservice|responsibility matrix'),
    ('Troubleshooting', r'troubleshoot|fault code'),
    ('Training', r'training|t-t-t|presentation|course'),
    ('Accessory / Kit Instructions', r'instructions|kit\b|kit |procedure'),
    ('Step-by-Step Procedure', r'unpack|undock|repack|docking|dock and|position|prep\b|load |power|functional check|demo|disconnect|install\b'),
    ('DCC Flyer', r'flyer'),
    ('Warehouse / Returns', r'warehouse|pallet|bracket book|banding|repack'),
    ('Forklift / Site Form', r'forklift|site check'),
]


def doc_type(name):
    n = name.lower()
    if n.endswith(('.mp4', '.mov')):
        return 'Video'
    for t, rx in RULES:
        if re.search(rx, n):
            return t
    return 'Other Document'


def bulletin_no(name):
    m = re.match(r'^(?:Video )?Bulletin (\d{3,4})([A-Z]?)\b', name)
    return (m.group(1) + m.group(2)) if m else ''


def clean(t):
    return re.sub(r'\s+', ' ', t.replace('®', '').replace('™', '')).strip()


def build(pages, atts):
    docs = []
    for pid, name, size, *rest in atts:
        pg = pages[pid]
        title, kind, g = pg['title'], page_kind(pg['title']), None
        # "Checklist Files" sub-pages are empty shells: send drivers to the product page above them
        if kind == 'Checklist Files' and pg['parent'] in pages:
            g = pg['parent']
            title = pages[g]['title']
        rec = dict(
            n=re.sub(r'\.(pdf|mp4|mov)$', '', name, flags=re.I),
            t=doc_type(name),
            c=page_codes(pg['title']) if kind in ('Product / Accessory', 'Checklist Files', 'Videos') else '',
            b=bulletin_no(name),
            p=clean(title),
            pid=pid,
            f=name,
            s=round(size / 1048576, 1) if size else None,
            x=name.rsplit('.', 1)[-1].upper(),
        )
        if g:
            rec['g'] = g
        # a "/" in a file name breaks the normal download link; use the attachment's own link instead
        if '/' in name and rest and rest[0]:
            rec['u'] = rest[0].split('?')[0]
        docs.append(rec)
    return docs


def main(out='data.json'):
    pages, atts = fetch()
    pages = {k: v for k, v in pages.items() if k == HOME or HOME in v['anc']}
    atts = [a for a in atts if a[0] in pages]
    docs = build(pages, atts)

    try:
        old = json.load(open(out))
        old_n = len(old if isinstance(old, list) else old['docs'])
    except Exception:
        old, old_n = None, 0
    if old_n and len(docs) < old_n * MIN_SHARE:
        sys.exit(f'Stopped: only {len(docs)} documents found, last run had {old_n}. data.json left unchanged.')
    if not docs:
        sys.exit('Stopped: no documents found. data.json left unchanged.')

    prev = old['docs'] if isinstance(old, dict) else old
    if prev == docs:
        print(f'No changes ({len(docs)} documents).')
        return
    json.dump(dict(updated=datetime.now(timezone.utc).isoformat(timespec='seconds'), docs=docs),
              open(out, 'w'), ensure_ascii=False, separators=(',', ':'))
    print(f'Updated: {len(docs)} documents from {len(pages)} pages (was {old_n}).')


if __name__ == '__main__':
    main()
