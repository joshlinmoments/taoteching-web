#!/usr/bin/env python3
"""Sync Tao Te Ching Google Sheet data to index.html.
Usage: python3 sync_ttc.py [--dry-run]
"""

import csv, io, re, sys, urllib.request
from pathlib import Path

SHEET_URL = (
    "https://docs.google.com/spreadsheets/d/"
    "1vo8Kt3NYk_zOw4Jny7FyMTiUW7OTGib8bobqs9Pz-wg"
    "/export?format=csv&gid=2140898367"
)
HTML_PATH = Path(__file__).parent / "index.html"

COL_ENG_TITLE  = 1
COL_ENGLISH    = 2
COL_ZH_NAME    = 6
COL_CHINESE    = 7
COL_COMMENTARY    = 8
COL_DISCUSSION    = 9
COL_EN_DISCUSSION = 10

# Chinese ordinals for chapters 1-81, longest-first to prevent prefix clashes
# e.g. "第二十" must be checked before "第二"
_NUMS = [
    "一","二","三","四","五","六","七","八","九","十",
    "十一","十二","十三","十四","十五","十六","十七","十八","十九","二十",
    "二十一","二十二","二十三","二十四","二十五","二十六","二十七","二十八","二十九","三十",
    "三十一","三十二","三十三","三十四","三十五","三十六","三十七","三十八","三十九","四十",
    "四十一","四十二","四十三","四十四","四十五","四十六","四十七","四十八","四十九","五十",
    "五十一","五十二","五十三","五十四","五十五","五十六","五十七","五十八","五十九","六十",
    "六十一","六十二","六十三","六十四","六十五","六十六","六十七","六十八","六十九","七十",
    "七十一","七十二","七十三","七十四","七十五","七十六","七十七","七十八","七十九","八十","八十一",
]
ORDINAL_MAP = sorted(
    {f"第{n}": i + 1 for i, n in enumerate(_NUMS)}.items(),
    key=lambda x: -len(x[0])
)


def zh_name_to_ch(zh_name):
    for suffix, num in ORDINAL_MAP:
        if zh_name.endswith(suffix):
            return num
    return None


def strip_ordinal(zh_name):
    for suffix, _ in ORDINAL_MAP:
        if zh_name.endswith(suffix):
            return zh_name[: -len(suffix)]
    return zh_name


# CJK Radicals Supplement → standard CJK equivalents
# These variant forms can appear in spreadsheet data and look subtly different
_CJK_RADICAL_FIX = str.maketrans({
    '⺟': '母',  # U+2E9F
    '⺠': '民',  # U+2EA0
    '⺾': '艹',  # U+2EBE
    '⻄': '西',  # U+2EC4
    '⻑': '長',  # U+2ED1
    '⻝': '食',  # U+2EDD
    '⽎': '民',  # U+2F4E Kangxi radical
})

def normalize_cjk(text):
    return text.translate(_CJK_RADICAL_FIX)

def to_br(text):
    return (normalize_cjk(text)
            .replace('\r\n', '\n').replace('\r', '\n')
            .replace('\n', '<br>').replace('`', "'"))

# ── Discussion formatter – auto-detects headings and Q&A ────────────────────

_ZH_H_EXACT = frozenset({
    '概覽', '概述',
    '核心概念或理論', '核心概念與理論', '核心概念',
    '提出的重要問題', '重要提問', '重要問題',
    '重點摘要與學習目標', '重點摘要', '學習目標',
    '相關問答', '問答',
    '補充資源', '補充資源和後續閱讀',
    '可行的後續步驟/作業', '行動步驟/作業', '行動步驟',
    '後續步驟', '作業', '總結', '知道・道學讀書會',
})
_ZH_TOPIC_RE = re.compile(r'^主題[一二三四五六七八九十百\d]+[：:]')
_ZH_Q_RE     = re.compile(
    r'^(點傳師|講師)[：:]'
    r'|^問[（(（][^）)）]*[）)）][：:]?'
    r'|^問\s*[：:]'
)
_ZH_A_RE     = re.compile(
    r'^(前賢[甲乙丙丁]?|學員|線上學員)[：:]'
    r'|^答[（(（][^）)）]*[）)）][：:]?'
    r'|^答\s*[：:]'
)

_EN_H_EXACT = frozenset({
    'Overview', 'Key Takeaways', 'Discussion Highlights',
    'Key Concepts or Theories', 'Important Questions Raised',
    'Key Takeaways and Summary of Learning Objectives',
    'Relevant Q&A', 'Supplementary Resources',
    'Supplementary Resources and References',
    'Key Points', 'Key Insights',
    'The Discussion', 'The Dialogue', 'The Story',
    'The Evolution', 'Historical Context',
    'Beautiful Imagery', 'Memorable Exchange',
    'The Insight', 'The Cycle', 'Conclusion',
    'Organization',
})
_EN_CLASS_RE = re.compile(r'^Class \d+[：:]', re.I)
_EN_TOPIC_RE = re.compile(r'^Topic \d+[：:]', re.I)
_EN_Q_RE     = re.compile(r'^(Question|Q)\s*[：:]', re.I)
_EN_A_RE     = re.compile(r'^(Answer|A)\s*[：:]', re.I)
_EN_MASTER_RE = re.compile(r'^Master\b[^：:]*[：:]')
_EN_PART_RE   = re.compile(r'^Participant\s*[A-Z]?\s*[：:]')


def _disc_kind(s):
    """Classify a single stripped line for discussion rendering."""
    if not s:                              return 'blank',  s
    if s.startswith('## '):               return 'h',      s[3:]
    if s.startswith('### '):              return 'sh',     s[4:]
    if s in _ZH_H_EXACT:                 return 'h',      s
    if _ZH_TOPIC_RE.match(s):            return 'h',      s
    if s in _EN_H_EXACT:                 return 'h',      s
    if _EN_CLASS_RE.match(s):            return 'h',      s
    if _EN_TOPIC_RE.match(s):            return 'h',      s
    if _ZH_Q_RE.match(s):               return 'q',      s
    if _ZH_A_RE.match(s):               return 'a',      s
    if _EN_Q_RE.match(s):               return 'q',      s
    if _EN_A_RE.match(s):               return 'a',      s
    if _EN_MASTER_RE.match(s):          return 'q',      s
    if _EN_PART_RE.match(s):            return 'a',      s
    if s.startswith('- ') or s.startswith('• '):
        return 'li', s[2:]
    return 'body', s


def to_br_disc(text):
    """Render discussion notes as readable HTML with headings and Q&A blocks."""
    lines = (normalize_cjk(text)
             .replace('\r\n', '\n').replace('\r', '\n')
             .replace('`', "'")
             .split('\n'))
    out = []
    buf = []       # paragraph accumulator
    in_list = False

    def flush():
        nonlocal in_list
        if in_list:
            out.append('</ul>')
            in_list = False
        if buf:
            out.append('<div class="disc-p">' + '<br>'.join(buf) + '</div>')
            buf.clear()

    for raw in lines:
        s = raw.strip()
        kind, content = _disc_kind(s)
        if kind == 'blank':
            flush()
        elif kind == 'h':
            flush()
            out.append(f'<div class="disc-h">{content}</div>')
        elif kind == 'sh':
            flush()
            out.append(f'<div class="disc-sh">{content}</div>')
        elif kind == 'q':
            flush()
            out.append(f'<div class="disc-q">{content}</div>')
        elif kind == 'a':
            flush()
            out.append(f'<div class="disc-a">{content}</div>')
        elif kind == 'li':
            if buf:
                flush()
            if not in_list:
                out.append('<ul class="disc-ul">')
                in_list = True
            out.append(f'<li>{content}</li>')
        else:
            if in_list:
                flush()
            buf.append(content)

    flush()
    return ''.join(out)

def maybe_disc(text):
    """Pass pre-rendered disc HTML through; otherwise render plain text."""
    cleaned = normalize_cjk(text).replace('`', "'")
    if '<div class="disc-' in cleaned:
        return cleaned
    return to_br_disc(text)

def to_plain(text):
    """Strip all line breaks — for fields that should be a single paragraph."""
    return (normalize_cjk(text)
            .replace('\r\n', ' ').replace('\r', ' ').replace('\n', ' ')
            .replace('`', "'").strip())


def fetch_csv():
    print("  Connecting to Google Sheets...")
    with urllib.request.urlopen(SHEET_URL, timeout=20) as r:
        return r.read().decode('utf-8')


def parse_sheet(csv_text):
    reader = csv.reader(io.StringIO(csv_text))
    rows = list(reader)

    chapter_rows = {}  # ch_num -> list of rows
    pending_ch = None  # track current chapter for rows with empty 中文篇名

    for row in rows[1:]:  # skip header
        if len(row) <= COL_ZH_NAME:
            continue

        zh_name = row[COL_ZH_NAME].strip()

        if zh_name:
            ch_num = zh_name_to_ch(zh_name)
            if not ch_num:
                continue  # intro / non-chapter row
            pending_ch = ch_num
        else:
            ch_num = pending_ch  # continuation of split chapter

        if ch_num is None:
            continue

        chapter_rows.setdefault(ch_num, []).append(row)

    result = {}
    for ch_num, rlist in chapter_rows.items():

        def first(col):
            return next((r[col] for r in rlist if len(r) > col and r[col].strip()), '')

        def concat(col, sep='\n'):
            parts = [r[col] for r in rlist if len(r) > col and r[col].strip()]
            return sep.join(parts)

        zh_name_first = first(COL_ZH_NAME)
        result[ch_num] = {
            'classical':   strip_ordinal(zh_name_first) if zh_name_first else '',
            'title':       to_br(first(COL_ENG_TITLE)),
            'english':     to_br(first(COL_ENGLISH)),
            'chinese':     to_br(concat(COL_CHINESE, '\n')),
            'commentary':  to_plain(concat(COL_COMMENTARY, ' ')),
            'discussion':    maybe_disc(concat(COL_DISCUSSION, '\n\n')),
            'en_discussion': maybe_disc(concat(COL_EN_DISCUSSION, '\n\n')),
        }

    return result


def update_field(html, ch_num, field, new_val):
    # Scope replacement to within this chapter's block only.
    start_pat = re.compile(r'num:\s*' + str(ch_num) + r'[,\s]')
    next_pat  = re.compile(r'num:\s*' + str(ch_num + 1) + r'[,\s]')

    m_start = start_pat.search(html)
    if not m_start:
        return html, 0
    # Use compiled pattern .search(string, pos) — NOT re.search(pattern, string, pos)
    # because re.search's 3rd arg is flags, not pos
    m_next = next_pat.search(html, m_start.end())
    slice_end = m_next.start() if m_next else len(html)

    section = html[m_start.start():slice_end]
    field_pat = re.compile(re.escape(field) + r':\s*`([^`]*)`')
    def repl(m):
        return field + ': `' + new_val + '`'
    new_section, n = field_pat.subn(repl, section, count=1)
    if n == 0:
        return html, 0
    return html[:m_start.start()] + new_section + html[slice_end:], n


def main():
    dry_run = '--dry-run' in sys.argv

    csv_text = fetch_csv()
    sheet = parse_sheet(csv_text)
    print(f"  Parsed {len(sheet)} chapters from spreadsheet")

    html = HTML_PATH.read_text(encoding='utf-8')
    changes = []

    for ch_num in sorted(sheet):
        data = sheet[ch_num]
        for field in ('title', 'classical', 'english', 'chinese', 'commentary', 'discussion', 'en_discussion'):
            val = data.get(field, '')
            if not val:
                continue
            new_html, n = update_field(html, ch_num, field, val)
            if n == 0:
                print(f"  WARNING: ch{ch_num}.{field} — pattern not found in HTML, skipped")
            elif new_html != html:
                changes.append(f"ch{ch_num}.{field}")
                html = new_html

    if not changes:
        print("Already up to date — nothing changed.")
        return 0

    print(f"\n  Updated fields: {', '.join(changes)}")

    if dry_run:
        print("[dry-run] File not written; git not touched.")
        return 0

    HTML_PATH.write_text(html, encoding='utf-8')
    print(f"  Saved {HTML_PATH.name}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
