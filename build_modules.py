#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Bro. Ed
"""Convert HistoricalChristianFaith/Commentaries-Database (commentaries.sqlite)
into Timotheos / theWord public-domain .cmt.twm.zip commentary modules and a
Timotheos catalog.json.

Packaging tiers:
  1. Complete Public Domain Set (all PD authors combined, chronological per verse)
  2. Era Packs (Ante-Nicene, Nicene & Post-Nicene, Medieval, Reformation & Historic)
  3. Top 40 Major Authors (individual .cmt.twm.zip modules)
"""

import argparse
import collections
import datetime
import html
import json
import os
import re
import sqlite3
import tempfile
import zipfile
from pathlib import Path

BOOKS = {
    'genesis': (1, 'Genesis'), 'exodus': (2, 'Exodus'), 'leviticus': (3, 'Leviticus'),
    'numbers': (4, 'Numbers'), 'deuteronomy': (5, 'Deuteronomy'), 'joshua': (6, 'Joshua'),
    'judges': (7, 'Judges'), 'ruth': (8, 'Ruth'), '1samuel': (9, '1 Samuel'),
    '2samuel': (10, '2 Samuel'), '1kings': (11, '1 Kings'), '2kings': (12, '2 Kings'),
    '1chronicles': (13, '1 Chronicles'), '2chronicles': (14, '2 Chronicles'),
    'ezra': (15, 'Ezra'), 'nehemiah': (16, 'Nehemiah'), 'esther': (17, 'Esther'),
    'job': (18, 'Job'), 'psalms': (19, 'Psalms'), 'proverbs': (20, 'Proverbs'),
    'ecclesiastes': (21, 'Ecclesiastes'), 'songofsolomon': (22, 'Song of Solomon'),
    'isaiah': (23, 'Isaiah'), 'jeremiah': (24, 'Jeremiah'), 'lamentations': (25, 'Lamentations'),
    'ezekiel': (26, 'Ezekiel'), 'daniel': (27, 'Daniel'), 'hosea': (28, 'Hosea'),
    'joel': (29, 'Joel'), 'amos': (30, 'Amos'), 'obadiah': (31, 'Obadiah'),
    'jonah': (32, 'Jonah'), 'micah': (33, 'Micah'), 'nahum': (34, 'Nahum'),
    'habakkuk': (35, 'Habakkuk'), 'zephaniah': (36, 'Zephaniah'), 'haggai': (37, 'Haggai'),
    'zechariah': (38, 'Zechariah'), 'malachi': (39, 'Malachi'),
    'matthew': (40, 'Matthew'), 'mark': (41, 'Mark'), 'luke': (42, 'Luke'),
    'john': (43, 'John'), 'acts': (44, 'Acts'), 'romans': (45, 'Romans'),
    '1corinthians': (46, '1 Corinthians'), '2corinthians': (47, '2 Corinthians'),
    'galatians': (48, 'Galatians'), 'ephesians': (49, 'Ephesians'),
    'philippians': (50, 'Philippians'), 'colossians': (51, 'Colossians'),
    '1thessalonians': (52, '1 Thessalonians'), '2thessalonians': (53, '2 Thessalonians'),
    '1timothy': (54, '1 Timothy'), '2timothy': (55, '2 Timothy'), 'titus': (56, 'Titus'),
    'philemon': (57, 'Philemon'), 'hebrews': (58, 'Hebrews'), 'james': (59, 'James'),
    '1peter': (60, '1 Peter'), '2peter': (61, '2 Peter'), '1john': (62, '1 John'),
    '2john': (63, '2 John'), '3john': (64, '3 John'), 'jude': (65, 'Jude'),
    'revelation': (66, 'Revelation'),
    # Deuterocanonical / Apocrypha (matching Timotheos canon.js IDs)
    'tobit': (67, 'Tobit'), 'judith': (68, 'Judith'), 'wisdom': (70, 'Wisdom'),
    'sirach': (71, 'Sirach'), 'baruch': (72, 'Baruch'),
    'prayerofazariah': (74, 'Prayer of Azariah'),
    '1maccabees': (77, '1 Maccabees'), '2maccabees': (78, '2 Maccabees'),
}


def parse_year(ts, default_year):
    if ts is not None:
        try:
            y = int(ts)
            if -2000 <= y <= 2100 and y != 0:
                return y
        except Exception:
            pass
    if default_year:
        m = re.search(r'(-?\d{1,4})', str(default_year))
        if m:
            y = int(m.group(1))
            if 'bc' in str(default_year).lower() and y > 0:
                y = -y
            return y
    return None


def fmt_year(y):
    if y is None:
        return ''
    return f'BC {abs(y)}' if y < 0 else f'AD {y}'


def fmt_ref(book_title, c1, v1, c2, v2):
    if c1 == c2:
        return f'{book_title} {c1}:{v1}' if v1 == v2 else f'{book_title} {c1}:{v1}–{v2}'
    return f'{book_title} {c1}:{v1}–{c2}:{v2}'


def slugify(name):
    s = re.sub(r'[^A-Za-z0-9]+', '_', str(name or '')).strip('_')
    return s[:64] or 'Author'


def safe_url(u):
    u = str(u or '').strip()
    return u if u.startswith(('http://', 'https://')) else ''


def rtf_escape(s: str) -> str:
    """Escape plain text for RTF using signed 16-bit \\uN? escapes for non-ASCII characters."""
    s = html.unescape(str(s or ''))
    out = []
    for ch in s:
        code = ord(ch)
        if ch == '\\':
            out.append('\\\\')
        elif ch == '{':
            out.append('\\{')
        elif ch == '}':
            out.append('\\}')
        elif ch == '\r':
            continue
        elif ch == '\n':
            out.append('\\line ')
        elif 32 <= code <= 126:
            out.append(ch)
        elif code <= 0xFFFF:
            signed = code if code <= 32767 else code - 65536
            out.append(f'\\u{signed}?')
        else:
            # Encode astral plane code point as UTF-16 surrogate pair
            u = code - 0x10000
            hi = 0xD800 + (u >> 10)
            lo = 0xDC00 + (u & 0x3FF)
            out.append(f'\\u{hi - 65536}?\\u{lo - 65536}?')
    return ''.join(out)


def rtf_url(u: str) -> str:
    return u.replace('\\', '\\\\').replace('"', '\\"').replace('{', '\\{').replace('}', '\\}')


def render_entry_rtf(row, is_first=False):
    author = rtf_escape(row['author'])
    ref_str = rtf_escape(row['ref_str'])
    yr_str = fmt_year(row['year'])
    yr_rtf = f'   \\cf3\\b\\fs18 [{rtf_escape(yr_str)}]\\b0\\fs22\\cf0' if yr_str else ''
    prefix = '' if is_first else '\\pard\\sb40\\sa80\\cf2\\brdrb\\brdrs\\brdrw10\\brsp40 \\par'
    header = (
        f'{prefix}'
        f'\\pard\\sb80\\sa60\\f1\\fs22 '
        f'\\b {author}\\b0  '
        f'\\cf2\\i\\fs19 on {ref_str}\\i0\\fs22\\cf0'
        f'{yr_rtf}\\par'
    )
    body_text = html.unescape(str(row['txt'] or '')).strip()
    paras = [p.strip() for p in re.split(r'\n\s*\n', body_text) if p.strip()]
    body_rtf = ''.join(f'\\pard\\sb40\\sa80\\f0\\fs21\\cf0 {rtf_escape(p)}\\par' for p in paras)

    src_title = html.unescape(str(row['source_title'] or '')).strip()
    src_url = safe_url(row['source_url'])
    src_rtf = ''
    if src_title and src_url:
        src_rtf = (
            f'\\pard\\sb20\\sa100\\f1\\fs18\\cf2 Source: '
            f'{{\\field{{\\*\\fldinst{{HYPERLINK "{rtf_url(src_url)}"}}}}'
            f'{{\\fldrslt{{\\cf4\\ul {rtf_escape(src_title)} \\u8599?\\ulnone\\cf0}}}}}}'
            f'\\cf0\\par'
        )
    elif src_title:
        src_rtf = f'\\pard\\sb20\\sa100\\f1\\fs18\\cf2 Source: \\i {rtf_escape(src_title)}\\i0\\cf0\\par'
    elif src_url:
        src_rtf = (
            f'\\pard\\sb20\\sa100\\f1\\fs18\\cf2 Source: '
            f'{{\\field{{\\*\\fldinst{{HYPERLINK "{rtf_url(src_url)}"}}}}'
            f'{{\\fldrslt{{\\cf4\\ul Original text \\u8599?\\ulnone\\cf0}}}}}}'
            f'\\cf0\\par'
        )
    return header + body_rtf + src_rtf


def build_rtf_doc(items: list) -> str:
    # Color table: \cf1 dark ink, \cf2 muted gray, \cf3 warm gold/amber, \cf4 link blue
    header = (
        '{\\rtf1\\ansi\\ansicpg1252\\deff0'
        '{\\fonttbl{\\f0 Georgia;}{\\f1 Segoe UI;}}'
        '{\\colortbl;\\red30\\green30\\blue30;\\red115\\green120\\blue130;\\red175\\green110\\blue25;\\red45\\green110\\blue185;}'
        '\\viewkind4\\uc1 '
    )
    body = ''.join(render_entry_rtf(it, is_first=(idx == 0)) for idx, it in enumerate(items))
    return header + body + '}'


def build_twm_zip(out_zip: Path, twm_name: str, title: str, abbrev: str, description: str, about: str, rows: list):
    """Build a standard theWord/Timotheos .cmt.twm SQLite database (RTF content) and wrap it in a .zip."""
    # Group by (bi, c1, v1, v2) so Timotheos/theWord bible_refs matches verse ranges cleanly.
    # For cross-chapter ranges, clamp tvi to v1 on c1 while keeping full ref text in the entry header.
    grouped = collections.defaultdict(list)
    for r in rows:
        tvi = r['v2'] if r['c2'] == r['c1'] else r['v1']
        key = (r['bi'], r['c1'], r['v1'], max(r['v1'], tvi))
        grouped[key].append(r)

    if not grouped:
        return None

    today = datetime.date.today().isoformat()
    with tempfile.TemporaryDirectory() as td:
        twm_path = Path(td) / twm_name
        conn = sqlite3.connect(str(twm_path))
        cur = conn.cursor()
        cur.executescript('''
            PRAGMA journal_mode = OFF;
            PRAGMA synchronous = OFF;
            CREATE TABLE config (name TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE topics (
                id INTEGER PRIMARY KEY,
                pid INTEGER DEFAULT 0,
                subject TEXT,
                rel_order INTEGER DEFAULT 0,
                content_type TEXT DEFAULT 'rtf'
            );
            CREATE TABLE content (
                topic_id INTEGER PRIMARY KEY,
                data TEXT,
                data2 BLOB
            );
            CREATE TABLE bible_refs (
                topic_id INTEGER,
                bi INTEGER,
                ci INTEGER,
                fvi INTEGER,
                tvi INTEGER
            );
            CREATE INDEX idx_bible_refs_lookup ON bible_refs (bi, ci, fvi, tvi);
        ''')

        cfg = [
            ('title', title),
            ('abbrev', abbrev),
            ('type', '2'),
            ('content.type', 'rtf'),
            ('description', description),
            ('author', 'HistoricalChristian.Faith (Public Domain)'),
            ('about', about),
            ('lang', 'eng'),
            ('compressed', '0'),
            ('secure', '0'),
            ('encrypted', '0'),
            ('version.major', '1'),
            ('version.minor', '1'),
            ('version.date', today),
            ('schema.version', '1'),
        ]
        cur.executemany('INSERT INTO config (name, value) VALUES (?, ?)', cfg)

        topic_rows = []
        content_rows = []
        ref_rows = []

        for tid, key in enumerate(sorted(grouped.keys()), start=1):
            bi, ci, fvi, tvi = key
            items = grouped[key]
            items.sort(key=lambda x: (x['year'] if x['year'] is not None else 9999, x['author']))
            book_title = items[0]['book_title']
            subj = fmt_ref(book_title, ci, fvi, ci, tvi)
            rtf_body = build_rtf_doc(items)
            topic_rows.append((tid, 0, subj, tid, 'rtf'))
            content_rows.append((tid, rtf_body, None))
            ref_rows.append((tid, bi, ci, fvi, tvi))

        cur.executemany('INSERT INTO topics (id, pid, subject, rel_order, content_type) VALUES (?, ?, ?, ?, ?)', topic_rows)
        cur.executemany('INSERT INTO content (topic_id, data, data2) VALUES (?, ?, ?)', content_rows)
        cur.executemany('INSERT INTO bible_refs (topic_id, bi, ci, fvi, tvi) VALUES (?, ?, ?, ?, ?)', ref_rows)
        conn.commit()
        conn.close()

        out_zip.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(str(out_zip), 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
            zf.write(str(twm_path), arcname=twm_name)

    return {
        'size': out_zip.stat().st_size,
        'entries': len(rows),
        'topics': len(topic_rows),
    }


def load_public_domain_rows(sqlite_path: Path):
    conn = sqlite3.connect(str(sqlite_path))
    cur = conn.cursor()
    cur.execute('''
        SELECT
            c.father_name,
            c.append_to_author_name,
            c.ts,
            f.default_year,
            c.book,
            c.location_start,
            c.location_end,
            c.txt,
            c.source_url,
            c.source_title
        FROM commentary c
        LEFT JOIN father_meta f ON f.name = c.father_name
        WHERE COALESCE(f.modern_author, 0) = 0
          AND TRIM(COALESCE(c.source_url, '')) != ''
          AND TRIM(COALESCE(c.txt, '')) != ''
    ''')
    rows = []
    for father_name, append_author, ts, default_year, book, loc_s, loc_e, txt, src_url, src_title in cur.fetchall():
        bkey = re.sub(r'\s+', '', str(book or '').lower())
        binfo = BOOKS.get(bkey)
        if not binfo:
            continue
        bi, book_title = binfo
        try:
            ls = int(loc_s)
            le = int(loc_e) if loc_e is not None else ls
        except Exception:
            continue
        c1, v1 = divmod(ls, 1000000)
        c2, v2 = divmod(le, 1000000)
        if c1 <= 0 or v1 <= 0:
            continue
        if c2 <= 0 or v2 <= 0:
            c2, v2 = c1, v1
        author_disp = str(father_name or 'Unknown').strip()
        if append_author and str(append_author).strip():
            author_disp = f'{author_disp} {str(append_author).strip()}'
        year = parse_year(ts, default_year)
        rows.append({
            'father': str(father_name or 'Unknown').strip(),
            'author': author_disp,
            'year': year,
            'bi': bi,
            'book_title': book_title,
            'c1': c1, 'v1': v1, 'c2': c2, 'v2': v2,
            'ref_str': fmt_ref(book_title, c1, v1, c2, v2),
            'txt': txt,
            'source_url': src_url,
            'source_title': src_title,
        })
    conn.close()
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('sqlite_path', type=Path)
    ap.add_argument('out_dir', type=Path)
    ap.add_argument('--release-base', required=True, help='Base URL for release assets (no trailing slash)')
    ap.add_argument('--top-authors', type=int, default=40)
    args = ap.parse_args()

    print(f'Loading public-domain commentaries from {args.sqlite_path}...')
    rows = load_public_domain_rows(args.sqlite_path)
    print(f'Loaded {len(rows):,} public-domain excerpts.')

    args.out_dir.mkdir(parents=True, exist_ok=True)
    release_base = args.release_base.rstrip('/')
    today = datetime.date.today().isoformat()
    catalog_mods = []

    def add_pack(file_stem, title, abbrev, desc, pack_rows):
        if not pack_rows:
            return
        twm_name = f'{file_stem}.cmt.twm'
        zip_name = f'{twm_name}.zip'
        out_zip = args.out_dir / zip_name
        about = (
            f'{title} — {len(pack_rows):,} public-domain verse-by-verse excerpts compiled from '
            f'HistoricalChristianFaith/Commentaries-Database ({today}). '
            f'Licensed Public Domain.'
        )
        info = build_twm_zip(out_zip, twm_name, title, abbrev, desc, about, pack_rows)
        if not info:
            return
        print(f'  Built {zip_name}: {info["entries"]:,} excerpts, {info["topics"]:,} verse entries, {info["size"] / 1048576:.2f} MB')
        catalog_mods.append({
            'id': f'hcf:{file_stem}',
            'title': title,
            'language': 'English',
            'description': f'{desc} · {info["entries"]:,} excerpts · updated {today}',
            'licence': 'Public Domain (via HistoricalChristian.Faith)',
            'size': info['size'],
            'file': zip_name,
            'url': f'{release_base}/{zip_name}',
        })

    # Tier 1: Complete Public Domain Set
    add_pack(
        'HCF_Church_Fathers_Complete',
        'Church Fathers — Complete (Public Domain)',
        'HCF-All',
        'All public-domain Church Fathers & historical commentaries combined, chronological per verse',
        rows,
    )

    # Tier 2: Era Packs
    eras = [
        ('HCF_Era_Ante_Nicene', 'Era · Ante-Nicene Fathers (AD 100–325)', 'HCF-ANF',
         'Early Church Fathers before Nicaea (Irenaeus, Tertullian, Origen, Clement, Justin Martyr…)',
         lambda y: y is not None and y <= 325),
        ('HCF_Era_Nicene_Post_Nicene', 'Era · Nicene & Post-Nicene Fathers (AD 326–750)', 'HCF-NPNF',
         'Golden age of patristic commentary (Chrysostom, Augustine, Jerome, Ambrose, Cyril, Athanasius…)',
         lambda y: y is not None and 326 <= y <= 750),
        ('HCF_Era_Medieval', 'Era · Medieval Commentators (AD 751–1500)', 'HCF-Med',
         'Medieval Christian commentators (Aquinas, Bede, Alcuin, Bernard, Glossa Ordinaria…)',
         lambda y: y is not None and 751 <= y <= 1500),
        ('HCF_Era_Reformation_Historic', 'Era · Reformation & Historic (AD 1501+)', 'HCF-Ref',
         'Public-domain Reformation and post-Reformation historical commentators',
         lambda y: y is not None and y >= 1501),
    ]
    for stem, title, abbrev, desc, pred in eras:
        era_rows = [r for r in rows if pred(r['year'])]
        add_pack(stem, title, abbrev, desc, era_rows)

    # Tier 3: Top Major Authors
    by_author = collections.defaultdict(list)
    for r in rows:
        by_author[r['father']].append(r)

    top = sorted(by_author.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:args.top_authors]
    for father, arows in top:
        years = [r['year'] for r in arows if r['year'] is not None]
        yr_tag = f' ({fmt_year(min(years))})' if years else ''
        stem = f'HCF_Author_{slugify(father)}'
        abbrev = re.sub(r'[^A-Za-z0-9]', '', father)[:10] or 'HCF'
        add_pack(
            stem,
            f'{father}{yr_tag}',
            abbrev,
            f'Verse-by-verse commentary excerpts by {father}',
            arows,
        )

    catalog = {
        'name': 'Church Fathers (Historical Christian Faith)',
        'about': (
            f'Public-domain verse-by-verse commentaries from the Church Fathers & historical Christian writers '
            f'({len(catalog_mods)} packs: Complete Set, 4 Era Packs, and Top {len(top)} Major Authors; '
            f'sourced from HistoricalChristianFaith/Commentaries-Database, updated {today}).'
        ),
        'modules': catalog_mods,
    }
    cat_path = args.out_dir / 'catalog.json'
    cat_path.write_text(json.dumps(catalog, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    print(f'Wrote {cat_path} with {len(catalog_mods)} modules.')


if __name__ == '__main__':
    main()
