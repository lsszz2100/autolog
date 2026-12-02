"""체험단·기자단 글 (review_post.py)

두 가지 방식:
  1) 가이드 원고: 업체·대행사가 준 가이드를 해석해 원고를 만든다 (본문 1,500자 이상, 가이드의 필수 문구·키워드·해시태그 반영)
  2) 그대로 올리기: 사용자가 준 원고를 고치지 않고 그대로 올린다
     (기자단 원고 양식 '제목: / 키워드: / 대표사진 N번 / 지도 / 서론 / N번 이미지 - 설명'은 지시만 읽고 본문은 그대로)

본문 표기 (원고 안에서 쓰는 약속, 두 방식 공통)
  **굵게**   __밑줄__   ==형광펜==   {{빨강:글자색}}  (빨강·주황·노랑·초록·파랑·남색·보라·분홍·회색)
  ## 소제목          > 인용구 한 줄
  [사진:1] [영상:1] [클립:1]   그 자리에 1번 사진·영상·클립
  [스티커] [구분선] [지도] [지도:장소명] [링크:https://...]
사진·영상·클립 번호는 올린 순서이며, 원고에도 1번부터 차례대로 들어간다.
"""
import logging
import re
import time
from typing import Dict, List, Optional, Tuple

from config import banned_keywords, find_banned

_PORTAL = "\ub124\uc774\ubc84"  # 포털 이름(한글), 소스에 상표명을 직접 쓰지 않음

logger = logging.getLogger("naver.review")

MIN_GUIDE_CHARS = 1500          # 가이드 원고 최소 분량 (공백 제외)
MAX_GUIDE = 20000
MAX_NOTES = 10000

# 글자색 이름 → 에디터 팔레트 색 (팔레트에 있는 값만 쓸 수 있다)
COLORS = {
    "빨강": "#ff0010", "빨간": "#ff0010", "주황": "#ff9300", "노랑": "#ffd300", "초록": "#00a84b",
    "파랑": "#0078cb", "파란": "#0078cb", "남색": "#004e82", "보라": "#aa1f91", "분홍": "#ff008c",
    "회색": "#777777", "검정": "#000000",
}
HIGHLIGHT = "#fff593"           # ==형광펜== 배경색
DISCLOSURE_COLOR = "#8a8a8a"    # 대가성(협찬·제품 제공) 문구: 연한 회색
DISCLOSURE_PX = 15              # 대가성(공정위) 문구 글자 크기 (본문 16보다 조금 작게)
DISCLOSURE_GAP = 3              # 대가성 문구 뒤 빈 줄 수
DEFAULT_DISCLOSURE = "업체로부터 제품(서비스)을 제공받아 작성한 솔직한 후기입니다."
MEDIA_GAP = 2                   # 사진·영상·클립과 글 사이 빈 줄 수
HEADING_GAP_BEFORE = 2          # 소제목(큰 글씨) 앞 빈 줄 수 (앞 문단과 구분)
HEADING_GAP_AFTER = 1           # 소제목과 그 아래 본문 사이 빈 줄 수

MEDIA_RE = re.compile(r"^\[(사진|영상|클립):\s*(\d{1,2})\]$")
LINK_RE = re.compile(r"^\[링크:\s*(https?://\S+)\]$")
STICKER_RE = re.compile(r"^\[스티커(?::\s*(인사|포인트|주의|감사))?\]$")
_TOKEN_RE = re.compile(r"(\*\*|__|==|\{\{[^:{}]{1,4}:|\}\})")


_ZW = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff"), None)


def norm_marker(line: str) -> str:
    """AI가 섞어 쓰는 전각 문자·보이지 않는 문자를 정리한 줄 (표기 판별용)."""
    s = (line or "").translate(_ZW)
    try:
        import unicodedata
        s = unicodedata.normalize("NFKC", s)
    except ImportError:
        pass
    return s.strip()


def media_marker(line: str) -> Optional[Tuple[str, int]]:
    m = MEDIA_RE.match(norm_marker(line))
    return (m.group(1), int(m.group(2))) if m else None


MAP_RE = re.compile(r"^\[지도(\(자동\))?(?::\s*([^\]]{1,60}))?\]$")
AUTO_MAP = "[지도(자동):{}]"     # 원고에서 찾아 넣은 지도: 못 찾으면 지도 없이 발행


def map_marker(line: str) -> Optional[str]:
    """[지도] → '' (설정의 지도 검색어), [지도:장소명]·[지도(자동):장소명] → 장소명. 지도 줄이 아니면 None."""
    m = MAP_RE.match(norm_marker(line))
    return (m.group(2) or "").strip() if m else None


def map_optional(line: str) -> bool:
    """[지도(자동):…] 줄인지 (지도를 못 넣어도 발행은 계속)."""
    m = MAP_RE.match(norm_marker(line))
    return bool(m and m.group(1))


def parse_inline(line: str) -> List[Tuple[str, Dict]]:
    """한 줄의 강조 표기 → [(글자, {'bold','underline','highlight','color'})]. 짝이 안 맞는 표기는 글자 그대로."""
    parts = _TOKEN_RE.split(line)
    # 짝 맞는 표기만 서식으로 (홀수 개면 마지막 것은 글자로)
    counts = {t: parts.count(t) for t in ("**", "__", "==")}
    opens = sum(1 for p in parts if p.startswith("{{"))
    closes = parts.count("}}")
    state = {"bold": False, "underline": False, "highlight": False, "color": ""}
    seen = {"**": 0, "__": 0, "==": 0}
    color_depth = 0
    out: List[Tuple[str, Dict]] = []
    key = {"**": "bold", "__": "underline", "==": "highlight"}
    for p in parts:
        if not p:
            continue
        if p in key:
            seen[p] += 1
            if counts[p] % 2 == 1 and seen[p] == counts[p]:
                out.append((p, dict(state)))           # 짝 없는 마지막 표기
                continue
            state[key[p]] = not state[key[p]]
            continue
        if p.startswith("{{") and p.endswith(":"):
            name = p[2:-1].strip()
            if name in COLORS and closes > color_depth and opens:
                state["color"] = COLORS[name]
                color_depth += 1
                continue
            out.append((p, dict(state)))
            continue
        if p == "}}":
            if color_depth:
                color_depth -= 1
                state["color"] = ""
                continue
            out.append((p, dict(state)))
            continue
        out.append((p, dict(state)))
    # 같은 서식끼리 합치기
    merged: List[Tuple[str, Dict]] = []
    for t, s in out:
        if merged and merged[-1][1] == s:
            merged[-1] = (merged[-1][0] + t, s)
        else:
            merged.append((t, s))
    return merged


_DISC_GIVE = re.compile(r"제공\s*받|지원\s*받|원고료|협찬|소정의|대가|체험단")
_DISC_POST = re.compile(r"작성|후기|포스팅|리뷰|게시")


def is_disclosure(line: str) -> bool:
    """'업체로부터 제품을 제공받아 작성한 솔직한 후기입니다' 같은 대가성 표시 문구 한 줄."""
    s = (line or "").strip()
    if not s or is_heading(s) or is_quote(s) or is_special(s) or s.startswith("#"):
        return False
    t = plain_text(s)
    return len(t) <= 150 and bool(_DISC_GIVE.search(t)) and bool(_DISC_POST.search(t))


def line_html(line: str, heading_px: int = 24, body_px: int = 16, center: bool = False) -> str:
    """한 줄 → 에디터에 붙여넣을 HTML 문단 (굵게·밑줄·형광펜·글자색·소제목 크기·정렬).
    대가성 문구는 연한 회색·작은 글씨로 (본문·소제목 서식은 그대로)."""
    import html as _h
    s = (line or "").rstrip()
    align = ' style="text-align:center"' if center else ""
    if not s.strip():
        return f"<p{align}><br></p>"
    if is_disclosure(s):
        t = _h.escape(plain_text(s).strip())
        return (f'<p{align}><span style="font-size:{DISCLOSURE_PX}px">'
                f'<span style="color:{DISCLOSURE_COLOR}">{t}</span></span></p>')
    heading = is_heading(s)
    body = s.strip()[3:] if heading else s
    heading = heading or emoji_heading(s)
    out = []
    for text, st in parse_inline(body):
        if not text:
            continue
        t = _h.escape(text)
        t = re.sub(r"  +", lambda m: "&nbsp;" * len(m.group(0)), t)
        if st["underline"]:
            t = f"<u>{t}</u>"
        if st["bold"] or heading:
            t = f"<b>{t}</b>"
        style = []
        if st["color"]:
            style.append(f"color:{st['color']}")
        if st["highlight"]:
            style.append(f"background-color:{HIGHLIGHT}")
        if style:
            t = f'<span style="{";".join(style)}">{t}</span>'
        out.append(t)
    px = heading_px if heading else body_px
    return f'<p{align}><span style="font-size:{px}px">{"".join(out)}</span></p>'


_EMOJI_START = re.compile("^[\U0001F300-\U0001FAFF\u2600-\u27BF\u2B50\u2B55\u2705\u274C\u2728]")


def emoji_heading(line: str) -> bool:
    """'📍 매장 분위기' 처럼 이모지로 시작하는 짧은 한 줄 = 소제목 (기호 없는 원고의 소제목)."""
    s = (line or "").strip()
    return bool(_EMOJI_START.match(s)) and len(s) <= 30 and not re.search(r"[.?!]$|(다|요|죠)$", s)


def plain_text(line: str) -> str:
    """강조 표기를 뺀 글자만."""
    return "".join(t for t, _ in parse_inline(line))


def is_heading(line: str) -> bool:
    return (line or "").lstrip().startswith("## ")


QUOTE_RE = re.compile(r"^\[인용구?:\s*(.+?)\s*\]$")


def quote_text(line: str) -> Optional[str]:
    """인용구 줄이면 안쪽 글: "> 문장" 또는 "[인용:문장]"."""
    s = (line or "").lstrip()
    if s.startswith("> "):
        return s[2:]
    m = QUOTE_RE.match(norm_marker(s))
    return m.group(1) if m else None


def is_quote(line: str) -> bool:
    return quote_text(line) is not None


def is_special(line: str) -> bool:
    s = norm_marker(line)
    return bool(media_marker(s) or LINK_RE.match(s) or STICKER_RE.match(s) or s == "[구분선]" or map_marker(s) is not None)


def body_chars(lines: List[str]) -> int:
    """본문 글자 수 (공백·표기·사진 자리 제외)."""
    total = 0
    for l in lines:
        s = l.strip()
        if not s or is_special(s):
            continue
        if is_heading(s):
            s = s[3:]
        elif is_quote(s):
            s = quote_text(s)
        total += len(re.sub(r"\s+", "", plain_text(s)))
    return total


# ── 사진·영상·클립 순번 ──

def order_media(lines: List[str], counts: Dict[str, int], as_written: bool = True) -> List[str]:
    """[사진:N]·[영상:N]·[클립:N] 을 정리하고, 빠진 것도 모두 넣는다.
    사진: 원고에 쓴 번호가 겹치지 않으면 그 번호·위치 그대로(글 흐름에 맞춘 배치), 빠진 사진은 바로 앞 번호 사진 옆에.
    번호가 겹치거나 틀리면 위치만 단서로 삼아 2~4장씩 묶어 글 전체에 고르게 나눈다. 영상·클립은 나온 순서대로."""
    n_photo = counts.get("사진", 0)
    out: List[str] = []
    nxt = {k: 1 for k in counts}
    groups: List[Tuple[int, List[int]]] = []          # (out 안 자리 표시 위치, 그 자리에 쓴 사진 번호들)
    for l in lines:
        mm = media_marker(l)
        if not mm:
            out.append(l)
            continue
        kind, num = mm
        if kind == "사진":
            if n_photo:
                if groups and groups[-1][0] == len(out) - 1 and out[-1] == _PH:
                    groups[-1][1].append(num)          # 연속 줄 = 한 묶음
                else:
                    out.append(_PH)
                    groups.append((len(out) - 1, [num]))
            continue
        if nxt.get(kind, 1) > counts.get(kind, 0):
            continue                                   # 올린 개수보다 많은 자리는 버림
        out.append(f"[{kind}:{nxt[kind]}]")
        nxt[kind] += 1
    placed = _photos_as_written(out, groups, n_photo) if as_written else None
    if placed is None:                                 # 번호 대신 위치만 쓰고 올린 순서(1, 2, 3…)로 채운다
        k, seq = 0, []
        for i, g in groups:
            k += len(g)
            seq.append((i, k))
        placed = _place_photos(out, seq, n_photo)
    out = placed
    missing = [f"[{k}:{n}]" for k in ("영상", "클립") for n in range(nxt.get(k, 1), counts.get(k, 0) + 1)]
    if missing:
        out = spread_markers(out, missing)
    return out


_PH = "\0사진"


def _photos_as_written(out: List[str], groups: List[Tuple[int, List[int]]], n: int) -> Optional[List[str]]:
    nums = [x for _, g in groups for x in g]
    if not groups or len(set(nums)) != len(nums) or any(not 1 <= x <= n for x in nums):
        return None
    if len(nums) < max(1, n // 3):                    # 너무 적게 썼으면 위치 단서만 쓰는 쪽이 고르다
        return None
    grp = [list(g) for _, g in groups]
    for m in range(1, n + 1):
        if m in nums:
            continue
        lower = [x for x in nums if x < m]
        if lower:
            target = max(lower)
            for g in grp:
                if target in g:
                    g.insert(g.index(target) + 1, m)
                    break
        else:
            grp[0].insert(0, m)
        nums.append(m)
    at = {i: g for (i, _), g in zip(groups, grp)}
    res: List[str] = []
    for i, l in enumerate(out):
        if l == _PH:
            res.extend(f"[사진:{x}]" for x in at.get(i, []))
        else:
            res.append(l)
    return res


def _place_photos(out: List[str], spots: List[Tuple[int, int]], n: int) -> List[str]:
    """사진 자리 표시(\\0사진)를 실제 [사진:N] 묶음으로 바꾼다."""
    if not n:
        return [l for l in out if l != "\0사진"]
    if not spots:
        return spread_markers([l for l in out if l != "\0사진"], [f"[사진:{i}]" for i in range(1, n + 1)])
    # AI가 쓴 번호를 사진 전체 범위로 늘려 각 자리의 '마지막 사진 번호'로 (순서 유지, 자리마다 최소 1장)
    top = max(num for _, num in spots)
    ends: List[int] = []
    k = len(spots)
    for j, (_, num) in enumerate(spots):
        e = round(num * n / top) if top < n else min(num, n)
        e = max(e, (ends[-1] + 1) if ends else 1)
        e = min(e, n - (k - 1 - j))                    # 뒤 자리마다 1장은 남긴다
        ends.append(e)
    ends[-1] = n
    groups: List[List[int]] = []
    prev = 0
    for e in ends:
        groups.append(list(range(prev + 1, e + 1)))
        prev = e
    # 한 자리에 5장 이상이면 그 자리 ~ 다음 사진 자리 사이 문단으로 3장씩 나눠 보낸다
    pos = [p for p, _ in spots]
    ins: Dict[int, List[str]] = {}
    for j, g in enumerate(groups):
        if len(g) <= 4:
            ins.setdefault(pos[j], []).extend(f"[사진:{i}]" for i in g)
            continue
        nxt_pos = pos[j + 1] if j + 1 < len(pos) else len(out)
        paras = [i + 1 for i in range(pos[j] + 1, nxt_pos) if out[i].strip() and not is_special(out[i])
                 and not _TAG_LINE.fullmatch(out[i].strip())
                 and (i + 1 >= nxt_pos or not out[i + 1].strip())]
        chunks = [g[i:i + 3] for i in range(0, len(g), 3)]
        if not paras:
            ins.setdefault(pos[j], []).extend(f"[사진:{i}]" for i in g)
            continue
        ins.setdefault(pos[j], []).extend(f"[사진:{i}]" for i in chunks[0])
        rest = chunks[1:]
        for c_i, chunk in enumerate(rest):
            at = paras[min(len(paras) - 1, int(c_i * len(paras) / len(rest)))]
            ins.setdefault(at, []).extend(f"[사진:{i}]" for i in chunk)
    res: List[str] = []
    for i, l in enumerate(out):
        if i in ins and l != "\0사진":
            res.extend(ins[i])
        if l == "\0사진":
            res.extend(ins.get(i, []))
            continue
        res.append(l)
    if len(out) in ins:
        res.extend(ins[len(out)])
    return res


def spread_markers(lines: List[str], markers: List[str]) -> List[str]:
    """표시가 없는 사진 등을 문단 사이에 고르게 (앞에서부터 차례대로). 해시태그 줄 앞까지만."""
    if not markers:
        return lines
    end = len(lines)
    while end > 0 and (not lines[end - 1].strip() or lines[end - 1].strip().startswith("#") and not is_heading(lines[end - 1])):
        end -= 1
    # 문단 끝(다음 줄이 빈 줄이거나 소제목) 자리들
    spots = [i + 1 for i in range(end) if lines[i].strip() and not is_special(lines[i]) and not is_heading(lines[i])
             and (i + 1 >= end or not lines[i + 1].strip() or is_heading(lines[i + 1]) or is_special(lines[i + 1]))]
    # 이미 표시가 있는 자리보다 뒤쪽 문단에만 (번호 순서 유지). 그런 자리가 없으면 글 끝에
    last_marker = max([i for i, l in enumerate(lines[:end]) if media_marker(l)] or [-1])
    later = [s for s in spots if s > last_marker]
    if not later:
        return lines[:end] + markers + lines[end:]
    n = len(markers)
    picks = [later[min(len(later) - 1, int(j * len(later) / n))] for j in range(n)]
    ins: Dict[int, List[str]] = {}
    for at, mk in zip(picks, markers):
        ins.setdefault(at, []).append(mk)
    out: List[str] = []
    for i, l in enumerate(lines):
        if i in ins:
            out.extend(ins[i])
        out.append(l)
    if len(lines) in ins:
        out.extend(ins[len(lines)])
    return out


# ── 가이드 원고: 사진 묶음을 글 전체에 고르게 ──

PHOTO_GROUP_MAX = 4             # 한 묶음(콜라주) 최대 사진 수


def _regroup(groups: List[List[int]], n_total: int) -> List[List[int]]:
    """사진 묶음 다듬기: 1장짜리는 이웃 묶음에 붙이고(사진이 2장 이상일 때), 5장 이상은 2~4장씩 나눈다. 순서는 그대로."""
    gs = [list(g) for g in groups if g]
    if n_total >= 2:
        i = 0
        while i < len(gs) and len(gs) > 1:
            if len(gs[i]) == 1:
                if i == 0:
                    gs[1] = gs[0] + gs[1]
                elif i == len(gs) - 1 or len(gs[i - 1]) <= len(gs[i + 1]):
                    gs[i - 1] = gs[i - 1] + gs[i]
                else:
                    gs[i + 1] = gs[i] + gs[i + 1]
                del gs[i]
                i = max(0, i - 1)
                continue
            i += 1
    out: List[List[int]] = []
    for g in gs:
        if len(g) <= PHOTO_GROUP_MAX:
            out.append(g)
            continue
        k = -(-len(g) // 3)                            # 묶음 수 (3장 안팎씩 → 묶음이 많아져 글 전체에 고르게)
        base, extra = divmod(len(g), k)
        at = 0
        for j in range(k):
            size = base + (1 if j < extra else 0)
            out.append(g[at:at + size])
            at += size
    return out


def _prose(line: str) -> bool:
    s = (line or "").strip()
    return bool(s) and not is_special(s) and not is_heading(s) and not emoji_heading(s) and not is_quote(s) \
        and not is_disclosure(s) and not _TAG_LINE.fullmatch(s)


def balance_photos(lines: List[str]) -> List[str]:
    """가이드 원고의 사진을 2~4장 묶음으로 정리하고, 묶음을 글 처음부터 끝까지 고르게 놓는다.
    AI가 정한 자리가 고른 간격에서 크게 벗어나지 않으면 그 자리(글·사진 내용 맞춤)를 그대로 두고,
    사진이 위쪽에 몰리거나(글이 아래에만 남음) 한 자리에 몰린 경우만 글자 수 기준 고른 자리로 옮긴다.
    자리는 문단이 끝난 곳(소제목 바로 뒤·대가성 문구·인용구 사이는 피함). 사진 순서는 바꾸지 않는다."""
    base: List[str] = []
    groups: List[List[int]] = []
    anchors: List[int] = []
    for l in lines:
        mm = media_marker(l)
        if mm and mm[0] == "사진":
            if groups and all(not x.strip() for x in base[anchors[-1]:]):
                groups[-1].append(mm[1])               # 빈 줄만 사이에 둔 사진 = 같은 묶음
            else:
                groups.append([mm[1]])
                anchors.append(len(base))
            continue
        base.append(l)
    n = sum(len(g) for g in groups)
    if not n:
        return lines
    old = [(a, len(g)) for a, g in zip(anchors, groups)]
    groups = _regroup(groups, n)
    # 묶음이 나뉘거나 합쳐졌으면 원래 자리 단서는 사진 번호 순서로 다시 나눠 준다
    flat_pos: List[int] = []
    for a, size in old:
        flat_pos.extend([a] * size)
    at, anchors = 0, []
    for g in groups:
        anchors.append(flat_pos[at])
        at += len(g)
    end = _body_end(base)
    first_prose = next((i for i in range(end) if _prose(base[i])), None)
    if first_prose is None:
        return lines
    slots: List[int] = []                              # base[i] 앞에 넣을 수 있는 자리 i
    for i in range(first_prose + 1, end + 1):
        prev = next((j for j in range(i - 1, -1, -1) if base[j].strip()), None)
        if prev is None or not _prose(base[prev]):
            continue                                   # 바로 앞이 문단 끝일 때만 (소제목·인용구 바로 뒤 X)
        if i < end and base[i].strip() and _prose(base[i]) and prev == i - 1:
            continue                                   # 한 문단 안 줄바꿈 사이 X
        if slots and all(not x.strip() for x in base[slots[-1]:i]):
            continue                                   # 같은 문단 끝 (빈 줄만 차이)
        slots.append(i)
    if not slots:
        return lines
    cum = [0] * (len(base) + 1)
    for i, l in enumerate(base):
        cum[i + 1] = cum[i] + (len(plain_text(l).replace(" ", "")) if _prose(l) else 0)
    total = cum[end] or 1
    G = len(groups)
    if G > len(slots):                                 # 자리가 모자라면 이웃 묶음끼리 합친다 (최대 장수는 넘어도 됨)
        k = len(slots)
        flat = [x for g in groups for x in g]
        base_sz, extra = divmod(len(flat), k)
        groups, at = [], 0
        for j in range(k):
            size = base_sz + (1 if j < extra else 0)
            groups.append(flat[at:at + size])
            at += size
        anchors = anchors[:k]
        G = k
    spacing = total / G
    chosen: List[int] = []
    for j in range(G):
        target = total * (j + 0.5) / G
        lo = chosen[-1] if chosen else -1
        room = [s for s in slots if s > lo]
        room = room[:len(room) - (G - 1 - j)] if G - 1 - j else room   # 뒤 묶음 자리 남기기
        if not room:
            room = [s for s in slots if s > lo] or slots[-1:]
        near = min(room, key=lambda s: abs(cum[s] - target))
        own = min(room, key=lambda s: abs(s - anchors[j]))   # AI가 정한 자리(가장 가까운 문단 끝)
        chosen.append(own if abs(cum[own] - target) <= spacing * 0.35 else near)
    ins = dict(zip(chosen, groups))
    out: List[str] = []
    for i, l in enumerate(base + [None]):
        if i in ins:
            while out and not out[-1].strip():
                out.pop()
            out.append("")
            out.extend(f"[사진:{x}]" for x in ins[i])
            out.append("")
        if l is not None:
            out.append(l)
    return _tidy(out)


def space_paragraphs(lines: List[str]) -> List[str]:
    """가이드 원고의 문단 사이를 빈 줄 하나로 맞춘다 (AI가 빈 줄을 빼먹고 문단을 붙여 쓰는 경우).
    연달아 있는 사진 표기(한 묶음)는 붙여 둔다."""
    out: List[str] = []
    for l in lines:
        if l.strip() and out and out[-1].strip() and not (media_marker(l) and media_marker(out[-1])):
            out.append("")
        out.append(l)
    return out


# ── 자리를 정해 둔 영상 (숏폼 클립: 처음·중간·끝) ──

VIDEO_POS = ("top", "middle", "end")      # 처음(대가성 문구·인용구 바로 뒤) / 중간 / 끝(태그 앞)


def video_slots(videos: Dict[int, Dict]) -> Tuple[Dict[int, Dict], List[int], List[Tuple[int, str]]]:
    """영상 번호표를 '원고 자리대로' 영상 먼저, '자리 고정' 영상 뒤로 다시 매긴다.
    → (새 번호표, 원고 자리대로 영상의 원래 번호들, [(자리 고정 영상의 원래 번호, 자리)])"""
    free = [n for n in sorted(videos) if videos[n].get("pos") not in VIDEO_POS]
    fixed = [(n, videos[n]["pos"]) for n in sorted(videos) if videos[n].get("pos") in VIDEO_POS]
    order = free + [n for n, _ in fixed]
    return {i: videos[n] for i, n in enumerate(order, 1)}, free, fixed


def renumber_media(lines: List[str], kind: str, mapping: Dict[int, int]) -> List[str]:
    """[kind:N] 줄의 번호를 mapping 대로 바꾸고, mapping 에 없는 번호의 줄은 뺀다."""
    out: List[str] = []
    for l in lines:
        mm = media_marker(l)
        if mm and mm[0] == kind:
            if mm[1] in mapping:
                out.append(f"[{kind}:{mapping[mm[1]]}]")
            continue
        out.append(l)
    return out


def _body_end(lines: List[str]) -> int:
    """끝의 빈 줄·해시태그 줄을 뺀 본문 끝 위치."""
    end = len(lines)
    while end > 0 and (not lines[end - 1].strip()
                       or _TAG_LINE.fullmatch(lines[end - 1].strip()) and not is_heading(lines[end - 1])):
        end -= 1
    return end


def _slot_index(lines: List[str], pos: str) -> int:
    end = _body_end(lines)
    if pos == "top":                     # 맨 위 대가성 문구·인용구 다음 (소제목·본문 앞)
        i = 0
        while i < end and (not lines[i].strip() or is_disclosure(lines[i]) or is_quote(lines[i])):
            i += 1
        while i > 0 and not lines[i - 1].strip():
            i -= 1                       # 빈 줄 앞에 붙여 대가성 문구 뒤 간격은 그대로
        return i
    if pos == "middle":                  # 글자 수로 가운데쯤, 글 덩어리(문단+그 사진) 사이 — 문단과 그 사진 사이는 피함
        def head(l):
            return is_heading(l) or emoji_heading(l)
        def prose(l):
            return bool(l.strip()) and not is_special(l) and not head(l) and not is_quote(l) and not is_disclosure(l)
        total = sum(len(plain_text(l).replace(" ", "")) for l in lines[:end] if prose(l))
        best, best_d, acc, prev = None, None, 0, None   # prev: 바로 앞 글 줄(빈 줄 아님)의 위치
        for i in range(end):
            l = lines[i]
            if not l.strip():
                continue
            if (prose(l) or head(l)) and prev is not None and (prose(lines[prev]) or media_marker(lines[prev])):
                if not (prose(l) and prose(lines[prev]) and prev == i - 1):     # 한 문단 안 줄바꿈은 제외
                    d = abs(acc - total / 2)
                    if best_d is None or d < best_d:
                        best, best_d = prev + 1, d
            if prose(l):
                acc += len(plain_text(l).replace(" ", ""))
            prev = i
        return end if best is None else best
    return end


def place_fixed(lines: List[str], markers: List[Tuple[str, str]]) -> List[str]:
    """[(표시 줄, 자리)] 를 처음·중간·끝 자리에 넣는다 (같은 자리는 고른 순서대로 이어서). 앞뒤 빈 줄 하나."""
    lines = list(lines)
    for pos in ("middle", "end", "top"):
        group = [m for m, p in markers if p == pos]
        if not group:
            continue
        i = _slot_index(lines, pos)
        before = [""] if i > 0 and lines[i - 1].strip() else []
        after = [""] if i < len(lines) and lines[i].strip() else []
        lines[i:i] = before + group + after
    return lines


# ── 해시태그 ──

_TAG_LINE = re.compile(r"(#[^\s#]+\s*)+")


def split_hashtags(lines: List[str]) -> Tuple[List[str], List[str]]:
    """'#태그 #태그' 만 있는 줄을 떼어 태그 목록으로 (해시태그는 발행 때 글 맨 끝에 한 번 넣는다).
    '## 소제목' 은 해시태그가 아니다."""
    tags: List[str] = []
    body: List[str] = []
    for l in lines:
        s = l.strip()
        if s and not is_heading(s) and _TAG_LINE.fullmatch(s):
            tags += re.findall(r"#([^\s#]+)", s)
            continue
        body.append(l)
    while body and not body[-1].strip():
        body.pop()
    return body, tags


def merge_tags(*groups: List[str], limit: int = 30) -> List[str]:
    out: List[str] = []
    for g in groups:
        for t in g or []:
            t = re.sub(r"[\s#,]+", "", str(t))[:40]
            if t and t not in out:
                out.append(t)
    return out[:limit]


def parse_tags(text: str) -> List[str]:
    return merge_tags(re.split(r"[\s,#]+", text or ""))


# ── 꾸밈 기호 없애기 (가이드 원고는 기호 없이: **, ##, ==, __, >, {{색:}}) ──

_COLOR_RE = re.compile(r"\{\{[^:{}]{1,4}:([^{}]*)\}\}")


def strip_markup(line: str) -> str:
    s = line or ""
    if media_marker(s) or norm_marker(s).startswith("["):
        return s
    s = re.sub(r"^\s*#{2,6}\s+", "", s)                # ## 소제목 → 소제목
    m = re.match(r"^\s*>\s?(.+)$", s)
    if m:                                               # > 인용 → [인용:문장]
        return f"[인용:{strip_markup(m.group(1))}]"
    s = _COLOR_RE.sub(r"\1", s)
    s = s.replace("**", "").replace("__", "").replace("==", "").replace("~~", "").replace("`", "")
    s = re.sub(r"^\s*[*\-]\s+(?=\S)", "• ", s)          # 마크다운 목록 → 가운뎃점
    return s.rstrip()


# ── 가이드 필수 사항 (정규식으로 확실히 잡히는 것만) ──

def guide_requirements(guide: str) -> Dict:
    """가이드에서 해시태그·필수 키워드(횟수)·제목 키워드·필수 문구를 뽑는다."""
    req: Dict = {"hashtags": [], "keywords": {}, "title": [], "phrases": []}
    for l in (guide or "").splitlines():
        s = l.strip()
        if not s:
            continue
        req["hashtags"] += [t for t in re.findall(r"#([^\s#,]+)", s) if not re.match(r"\d", t)]
        m = re.match(r"^(.{0,30}?)[:：\]]\s*(.+)$", s)
        if not m:
            continue
        head, body = m.group(1), m.group(2).strip()
        if not body:
            continue
        if re.search(r"(태그|해시태그)", head):
            req["hashtags"] += [t for t in re.split(r"[\s,#/]+", body) if 1 < len(t) <= 30 and not re.search(r"\d+\s*개", t)]
            continue
        quoted = re.findall(r"[\'\"‘“「『]([^\'\"’”」』]{2,120})[\'\"’”」』]", body)
        if re.search(r"(문구|멘트|문장|고지)", head):
            if quoted:
                req["phrases"] += quoted
            elif len(body) >= 8 and not is_instruction(body):
                req["phrases"].append(re.sub(r"\s*\(.*?\)\s*$", "", body))
            continue
        if re.search(r"키워드", head):
            n = re.search(r"(\d+)\s*회", body)
            times = int(n.group(1)) if n else 1
            words = quoted or re.split(r"[,/·]|\s{2,}", re.sub(r"\d+\s*회\s*(이상)?", "", re.sub(r"\([^)]*\)", "", body)))
            for w in words:
                w = w.strip().strip(".")
                if 1 < len(w) <= 25:
                    if "제목" in head:
                        req["title"].append(w)
                    else:
                        req["keywords"][w] = max(req["keywords"].get(w, 0), times)
    req["hashtags"] = merge_tags(req["hashtags"])
    req["phrases"] = list(dict.fromkeys(p.strip() for p in req["phrases"] if p.strip()))[:10]
    return req


def _nospace(t: str) -> str:
    return re.sub(r"\s+", "", t or "")


_INSTR_RE = re.compile(
    r"(부탁\s*드|부탁합니다|바랍니다|해\s*주세요|해주세요|주시기|주십시오|기재|명시|표기해|삽입해|첨부해|넣어\s*주|작성해|작성\s*시|"
    r"필수|금지|지양|지침|가이드|포스팅\s*(상단|하단|맨)|원고\s*(상단|하단)|상단에|하단에|업로드\s*후|발행\s*후|URL\s*전달|링크\s*전달|"
    r"\d+\s*(장|자)\s*이상|\d+\s*회\s*이상\s*(넣|언급|노출|작성)|이상\s*(첨부|작성))")


def is_instruction(line: str) -> bool:
    """가이드에서 작성자에게 하는 지시·부탁 문장 (원고에 옮겨 적으면 안 되는 것). 공정위(대가) 문구 자체는 제외."""
    t = plain_text(line or "").strip()
    if not t or is_disclosure(t):
        return False
    return bool(_INSTR_RE.search(t))


def drop_copied_instructions(lines: List[str], guide: str) -> List[str]:
    """원고에 가이드의 지시문을 그대로 옮겨 적은 줄을 뺀다 (가이드에 있는 문장 + 지시 말투일 때만)."""
    g = _nospace(guide)
    out = []
    for l in lines:
        t = _nospace(plain_text(l))
        if len(t) >= 10 and not media_marker(l) and is_instruction(l) and (t in g or (len(t) >= 30 and t[:25] in g)):
            logger.info(f"📝 가이드 지시문을 원고에서 뺐습니다: {plain_text(l)[:60]}")
            continue
        out.append(l)
    return out


def disclosure_on_top(lines: List[str], req: Optional[Dict] = None) -> List[str]:
    """공정위(대가) 문구를 원고 맨 위로, 그 뒤 빈 줄 DISCLOSURE_GAP개. 없으면 가이드 문구 또는 기본 문장을 넣는다."""
    lines = list(lines)
    idx = next((i for i, l in enumerate(lines) if is_disclosure(l)), None)
    if idx is not None:
        top = lines.pop(idx).strip()
    else:
        top = next((p for p in (req or {}).get("phrases") or [] if is_disclosure(p)), DEFAULT_DISCLOSURE)
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return [top] + [""] * DISCLOSURE_GAP + lines


def space_media(lines: List[str]) -> List[str]:
    """사진·영상·클립 묶음 앞뒤에 빈 줄 하나 (원고 화면에서도 간격이 보이게)."""
    out: List[str] = []
    for i, l in enumerate(lines):
        is_m = bool(media_marker(l))
        prev_m = bool(out and media_marker(out[-1]))
        if is_m and out and out[-1].strip() and not prev_m:
            out.append("")
        elif not is_m and l.strip() and prev_m:
            out.append("")
        out.append(l)
    return out


def missing_requirements(title: str, lines: List[str], req: Dict) -> List[str]:
    body = _nospace("\n".join(plain_text(l) for l in lines))
    out = []
    for w in req.get("title") or []:
        if _nospace(w) not in _nospace(title):
            out.append(f"제목에 '{w}' 넣기")
    for w, n in (req.get("keywords") or {}).items():
        have = body.count(_nospace(w))
        if have < n:
            out.append(f"본문에 '{w}' {n}회 이상 (지금 {have}회)")
    for ph in req.get("phrases") or []:
        if _nospace(ph) not in body:
            out.append(f"문구 그대로 넣기: {ph}")
    return out


def _banned_rule() -> str:
    words = banned_keywords()
    if not words:
        return ""
    return ("\n[금지 키워드 - 가이드보다 우선]\n- 아래 단어와 그 단어가 가리키는 대상은 제목·소제목·본문·해시태그 어디에도 쓰지 마세요: "
            + ", ".join(words[:100]) + "\n")


def drop_banned(lines: List[str], words: List[str]) -> List[str]:
    """AI 원고에서 금지 키워드가 든 줄을 뺀다. 소제목에 있으면 그 단락까지. 사진 등 자리 표시와 대가성 문구는 남긴다."""
    if not words:
        return lines
    out: List[str] = []
    skip = False
    for l in lines:
        s = l.strip()
        if media_marker(s) or is_disclosure(s):
            out.append(l)
            continue
        if s and (is_heading(s) or emoji_heading(s)):
            skip = bool(find_banned(s, words))
            if skip:
                continue
        elif skip:
            continue
        if find_banned(s, words):
            continue
        out.append(l)
    return out


def banned_hits(title: str, lines: List[str], tags: List[str], words: List[str]) -> List[str]:
    """발행 전 점검: 금지 키워드가 있는 곳 설명. 법으로 넣어야 하는 대가성 문구는 검사하지 않는다."""
    if not words:
        return []
    out: List[str] = []
    w = find_banned(title, words)
    if w:
        out.append(f"제목: {w}")
    for l in lines:
        w = find_banned(l, words) if not is_disclosure(l) else ""
        if w:
            out.append(f"본문 '{l.strip()[:30]}': {w}")
    for t in tags or []:
        w = find_banned(t, words)
        if w:
            out.append(f"해시태그 {t}: {w}")
    return out


def _repair_prompt(guide: str, title: str, lines: List[str], missing: List[str]) -> str:
    body = "\n".join(lines)
    todo = "\n".join("- " + m for m in missing)
    return f"""아래 블로그 원고가 가이드의 필수 사항 일부를 지키지 못했습니다. 빠진 것을 모두 채워 고쳐 주세요.
[빠진 필수 사항]
{todo}

- 나머지 문장과 [사진:N] 같은 표기의 번호·위치·순서는 그대로 두고, 필요한 곳에 자연스럽게 넣거나 문장을 조금 고치세요.
- 제목을 고쳐야 하면 title도 고치세요. **, ##, ==, __, > 같은 꾸밈 기호는 쓰지 마세요.
{_banned_rule()}
<가이드>
{guide[:6000]}
</가이드>

<원고 제목>{title}</원고 제목>
<원고>
{body}
</원고>

JSON으로만 답하세요: {{"title": "제목", "contents": ["..."]}}"""


def _ai_lines(items) -> List[str]:
    """AI가 준 contents → 줄 목록. 한 항목에 여러 줄(사진 표기 포함)을 몰아 넣는 경우가 있어 줄마다 나눈다."""
    out: List[str] = []
    for it in items or []:
        if isinstance(it, (str, int, float)):
            out += [strip_markup(x) for x in str(it).replace("\r\n", "\n").split("\n")]
    return out


_ORDER_AI = """- 사진 배치 (가장 중요): 사진을 직접 보고 무엇이 찍혔는지 파악한 뒤, 올린 순서가 아니라 글의 흐름에 맞는 순서로 배치하세요. 사진과 바로 앞뒤 문단의 내용이 반드시 일치해야 합니다.
  · 제품 후기 흐름: 인사·제품 소개 → 택배·포장 상태 → 개봉 → 구성품 → 디자인·디테일 → 사용 모습·방법 → 사용 후 느낌·결과 → 마무리
  · 장소(맛집·카페·숙소 등) 흐름: 인사·소개 → 외관·입구 → 내부 분위기 → 메뉴판·가격 → 음식·음료 → 디저트·기타 → 마무리
  · 첫 사진 묶음은 인사·소개 문단 바로 뒤에, 그 글의 시작에 맞는 사진(제품이면 택배·포장·개봉 사진, 장소면 외관 사진)으로.
  · 가이드가 사진 순서·위치를 정하면 가이드가 우선입니다."""
_ORDER_MINE = """- 사진 배치 (가장 중요): 글쓴이가 사진 순서를 직접 정했습니다. 사진은 반드시 1번부터 올린 순서 그대로 차례대로 넣고(번호 순서를 바꾸지 말 것), 사진을 직접 보고 각 사진(묶음) 바로 앞뒤 문단이 그 사진 내용과 일치하도록 글의 흐름을 사진 순서에 맞춰 쓰세요. 첫 사진 앞에는 인사·소개 문단을 쓰세요."""


# ── 가이드 원고 생성 ──

def _prompt(guide: str, notes: str, brand: str, photo_descs: List[str], n_videos: int, clip_titles: List[str],
            min_chars: int, keep_order: bool = False) -> str:
    photos = "\n".join(f"- 사진 {i}: {d or '(설명 없음)'}" for i, d in enumerate(photo_descs, 1))
    clips = "\n".join(f"- 클립 {i}: {t}" for i, t in enumerate(clip_titles, 1))
    media = ""
    if photo_descs:
        media += (f"\n[올린 사진 {len(photo_descs)}장 - 번호는 올린 순서. 첨부 이미지도 사진 1번부터 같은 순서이니 실제 사진을 직접 보고 판단하세요]\n"
                  f"{photos}\n")
    if n_videos:
        media += f"\n[올린 영상 {n_videos}개]\n"
    if clip_titles:
        media += f"\n[넣을 클립 {len(clip_titles)}개]\n{clips}\n"
    return f"""당신은 {_PORTAL} 블로그 체험단·기자단 원고를 쓰는 전문 작가입니다.
아래 [가이드]는 업체·대행사가 준 작성 가이드입니다. 가이드를 꼼꼼히 해석해서, 가이드의 모든 요구를 지킨 블로그 원고를 쓰세요.

[가이드]
<가이드>
{guide}
</가이드>
{f'''
[업체·제품명] {brand}
''' if brand else ''}{f'''
[글쓴이 메모 - 실제로 겪은 내용, 가이드보다 우선하는 사실]
<메모>
{notes}
</메모>
''' if notes else ''}{media}
[가이드 해석·반영 규칙 - 가장 중요]
0. 무조건 가이드대로 쓰세요. 가이드 지시와 아래 규칙이 부딪히면 가이드가 우선입니다(단, 꾸밈 기호 금지는 지킬 것).
0-1. 가이드는 '작성자에게 주는 지시'입니다. 지시 문장은 원고에 옮겨 적지 말고, 해석해서 실제로 실행하세요.
   예) "관련 지침 변경으로 공정위 문구는 포스팅 상단에 기재 부탁드립니다" → 이 문장은 쓰지 말고, 공정위(대가 표시) 문구를 본문 맨 첫 줄에 넣는다.
   예) "사진 15장 이상 첨부해 주세요", "키워드 3회 이상 넣어 주세요", "업로드 후 URL 전달" → 원고에 쓰지 않고 그대로 지킨다.
   원고에는 블로그 독자가 읽을 문장만 쓰세요. 가이드에 따옴표로 정해 준 문구(공정위 문구·필수 멘트)만 그 문장 그대로 넣습니다.
1. 가이드에 있는 필수 사항을 하나도 빠뜨리지 마세요: 제목에 넣을 키워드, 본문 필수 키워드(횟수 지정이 있으면 그 횟수), 꼭 넣을 문구(대가 표시·협찬 문구·체험단 문구 등은 가이드 문장 그대로), 소개할 특징·장점, 가격·위치·영업시간 같은 정보, 링크·지도 삽입 요청, 사진·영상 위치 요청, 글 구성 순서.
2. 가이드의 금지 사항(쓰면 안 되는 표현·비교·과장)은 절대 쓰지 마세요.
3. 가이드에 해시태그·태그가 있으면 하나도 빼지 말고 전부 그대로 tags에 넣고(가이드 태그가 먼저), 모자라면 내용에 맞는 태그를 더해 10~15개를 채우세요. 가이드에 태그가 없어도 10~15개를 꼭 만드세요.
4. 대가(협찬·제품 제공·원고료) 표시 문구가 가이드에 있으면 그 문장 그대로, 없으면 "업체로부터 제품(서비스)을 제공받아 작성한 솔직한 후기입니다." 같은 문장을 본문 맨 첫 줄에 넣고, 그 뒤에 빈 줄을 3개 두세요. 가이드가 끝에도 넣으라고 하면 끝에도 넣으세요.
5. 가이드·메모·사진에 없는 사실을 지어내지 마세요: 수치·기간·효과·가격·주소·전화번호, 직원·사장님의 응대, 다른 손님 모습, 날씨, 함께 간 사람, 재방문 여부 같은 겪은 일. 확인되지 않은 효능을 단정하지 마세요. 체험 소감은 가이드·메모·사진에 근거한 범위에서 1인칭으로 자연스럽게 쓰고, 분량은 가이드에 있는 특징을 더 자세히 풀어 설명해서 채우세요.
6. 본문 분량은 공백 제외 {min_chars + 500:,}자 안팎으로 쓰세요(최소 {min_chars:,}자, 짧으면 다시 써야 합니다). 소제목 4~6개마다 2~4문단씩, 가이드의 특징·장점·사용법·느낌을 자세히 풀어 쓰면 됩니다. 가이드가 더 길게 요구하면 그 분량을 따르세요.
7. 말투·문체는 가이드가 정하면 그대로, 정하지 않으면 친근한 블로그 존댓말로 쓰세요.
{_banned_rule()}
[꾸밈 표기 - 가이드가 원하는 꾸밈을 아래 표기로 넣으세요]
- 기호 금지: **, ##, ###, ==, __, >, *, ~~, 백틱, {{{{색:글자}}}} 같은 마크다운·꾸밈 기호를 절대 쓰지 마세요. 강조하고 싶은 말도 기호 없이 문장으로만.
- 이모지: 가이드가 금지하지 않으면 문단·소제목에 어울리게 적당히 쓰세요(문단마다 0~2개). 가이드가 금지하면 쓰지 마세요.
- 소제목: 기호 없이 짧은 한 줄(앞에 어울리는 이모지 하나를 붙여도 됨, 예: "📍 매장 분위기"). 4~6개, 소제목 줄 앞뒤는 빈 줄.
- 인용구: "[인용:핵심 한 줄]" 한 줄로 2~3개 (도입부 한 줄 요약, 가장 좋았던 점, 마무리 한 줄 등). 인용구 안 글은 40자 이내. 가이드가 인용구를 정하면 그대로.
- 글은 가운데 정렬로 올라갑니다. 문단은 1~3문장으로 짧게 끊고 문단 사이에 빈 줄을 넣어 모바일에서 읽기 좋게 쓰세요.
- 그 밖에 줄 하나로: [구분선], [스티커], [지도:가게·장소 이름](가이드가 지도·위치 삽입을 원하면, 가이드에 나온 상호명 그대로), [링크:https://주소](가이드에 링크가 있으면 그 주소 그대로).
- 지도 줄 아래에 주소·전화번호를 따로 쓰지 마세요 (가이드에 주소가 있을 때만 가이드 그대로).
- 모든 표기는 반각 문자로 정확히 쓰세요 (예: [사진:1]). 전각 숫자·괄호를 쓰지 마세요.
- 사진 자리: "[사진:번호]" 한 줄에 하나. 모든 사진을 빠짐없이 딱 한 번씩 넣으세요.
{_ORDER_MINE if keep_order else _ORDER_AI}
- 사진은 1장씩 따로 흩지 말고, 같은 내용(같은 장면·같은 메뉴·같은 구성품)의 사진 2~4장을 연달아 묶어 한 자리에 넣고(묶음은 블로그에 콜라주 한 칸으로 들어갑니다)(예: "[사진:7]" "[사진:3]" "[사진:12]" 를 연속 줄로), 그 묶음 앞뒤 문단은 그 사진들의 내용을 이야기하세요. 묶음은 글 처음부터 끝까지 고르게 나누고, 남은 사진을 글 끝에 몰아넣지 마세요. 사진 설명 문장을 그대로 옮기지는 마세요.
- 영상 자리: "[영상:번호]", 클립 자리: "[클립:번호]" 한 줄씩. 1번부터 차례대로 모두 한 번씩, 가이드가 위치를 정하면 그 위치에.
- 위 표기([사진:N], [인용:...] 등 대괄호 표기) 말고 다른 표기는 쓰지 마세요.
- 본문 마지막 줄은 해시태그 한 줄(예: "#태그1 #태그2 ...")로 끝내세요. tags와 같은 태그.

[제목] 가이드의 제목 규칙(필수 키워드·글자 수·형식)을 지키고, 없으면 검색에 잘 걸리는 자연스러운 제목.

반드시 아래 JSON으로만 답하세요 (코드블록 금지):
{{
  "title": "제목",
  "contents": ["본문 첫 줄(대가 표시 문구)", "", "[인용:한 줄 요약]", "", "도입 문단", "", "[사진:1]", "[사진:2]", "", "📍 소제목", "", "문단", "...", "#태그1 #태그2"],
  "tags": ["태그1", "태그2"],
  "checklist": ["가이드 필수 사항을 어떻게 반영했는지 짧게"]
}}"""


def _expand_prompt(guide: str, title: str, lines: List[str], need: int) -> str:
    body = "\n".join(lines)
    have = body_chars(lines)
    add = max(need - have + 250, 400)
    return f"""아래 블로그 원고가 공백 제외 {have:,}자라 {need:,}자보다 짧습니다. 원고 마무리 앞에 넣을 내용을 새로 써 주세요.
- 공백 제외 {add:,}자 이상. 소제목 1~2개(기호 없이 이모지로 시작하는 짧은 한 줄)와 그 아래 문단 여러 개.
- 원고에 이미 있는 문장을 되풀이하지 말고, 가이드의 특징·장점·사용법·추천 대상·느낌을 더 자세히 풀어 쓰세요.
- 가이드의 지시 문장(…해 주세요, …기재 부탁드립니다 등)은 옮겨 적지 마세요.
- **, ##, ==, __, > 같은 꾸밈 기호, [사진:N] 같은 표기, 해시태그는 쓰지 마세요. 이모지는 적당히 써도 됩니다.
- 가이드·원고에 없는 수치·효과·가격·겪은 일을 지어내지 마세요.
{_banned_rule()}
<가이드>
{guide[:6000]}
</가이드>

<원고 제목>{title}</원고 제목>
<원고>
{body}
</원고>

JSON으로만 답하세요: {{"more": ["📍 소제목", "", "문단", "", "문단"]}}"""


def _insert_more(lines: List[str], more: List[str]) -> List[str]:
    """추가 문단을 마무리(마지막 소제목) 앞에, 소제목이 없으면 마지막 문단 앞에 넣는다."""
    heads = [i for i, l in enumerate(lines) if l.strip() and (is_heading(l) or emoji_heading(l))]
    at = heads[-1] if heads and heads[-1] > len(lines) // 2 else None
    if at is None:
        at = max((i for i, l in enumerate(lines) if l.strip() and not media_marker(l) and not is_quote(l)), default=len(lines))
    return lines[:at] + more + [""] + lines[at:]


def _photo_images(paths: List[str], limit: int = 30) -> List[Tuple[str, str]]:
    """사진 → AI에 보낼 작은 JPEG (base64). 실패한 사진은 건너뛰지 않고 빈 자리 없이 순서 유지가 어려우므로 전체를 포기."""
    import base64
    import io
    from PIL import Image, ImageOps
    out = []
    for p in paths[:limit]:
        im = ImageOps.exif_transpose(Image.open(p)).convert("RGB")
        im.thumbnail((448, 448))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=70)
        out.append(("image/jpeg", base64.b64encode(buf.getvalue()).decode()))
    return out


def generate_from_guide(guide: str, api_key: str, notes: str = "", brand: str = "",
                        photo_descs: Optional[List[str]] = None, n_videos: int = 0,
                        clip_titles: Optional[List[str]] = None, min_chars: int = MIN_GUIDE_CHARS,
                        photo_paths: Optional[List[str]] = None, keep_order: bool = False
                        ) -> Tuple[str, List[str], List[str], List[str]]:
    """가이드 → (제목, 본문 줄, 해시태그, 가이드 반영 체크리스트)."""
    import gemini_client
    from ai import WRITER_MODELS
    guide = (guide or "").strip()[:MAX_GUIDE]
    if not guide:
        raise ValueError("가이드 내용을 넣어 주세요.")
    if not (api_key or "").strip():
        raise ValueError("Gemini API 키가 필요합니다. [설정]에서 키를 넣어 주세요.")
    photo_descs = list(photo_descs or [])
    clip_titles = list(clip_titles or [])

    def accept(text: str):
        d = gemini_client.extract_json(text)
        return d if isinstance(d, dict) and d.get("contents") else None

    images = []
    if photo_paths and len(photo_paths) == len(photo_descs):
        try:                                              # 사진을 직접 보고 글·사진을 맞추게 한다
            images = _photo_images(photo_paths)
        except Exception as e:
            logger.warning(f"사진 첨부 실패 → 사진 설명만 사용: {e}")
            images = []
    data, model = gemini_client.generate(
        api_key.strip(), _prompt(guide, (notes or "").strip()[:MAX_NOTES], (brand or "").strip()[:100],
                                 photo_descs, n_videos, clip_titles, min_chars, keep_order),
        WRITER_MODELS, generation_config={"temperature": 0.7, "maxOutputTokens": 12000},
        timeout=90 if images else 40, accept=accept, images=images)
    logger.info(f"📝 체험단 가이드 원고 생성 ({model})")
    title = re.sub(r"\s+", " ", str(data.get("title") or "")).strip()[:100]
    lines = _ai_lines(data.get("contents"))
    first = next((i for i, l in enumerate(lines) if l.strip()), None)
    if first is not None and re.sub(r"\s+", "", lines[first]) == re.sub(r"\s+", "", title):
        del lines[first]                                  # 본문 첫 줄에 제목을 또 쓴 경우
    lines, body_tags = split_hashtags(lines)
    req = guide_requirements(guide)
    tags = merge_tags(req["hashtags"], [str(t) for t in data.get("tags") or []], body_tags)
    checklist = [str(c)[:200] for c in data.get("checklist") or []][:20]

    words = banned_keywords()
    lines = drop_banned(drop_copied_instructions(lines, guide), words)
    accept_more = lambda text: (lambda d: d if isinstance(d, dict) and d.get("more") else None)(gemini_client.extract_json(text))
    for attempt in range(3):
        if body_chars(lines) >= min_chars:
            break
        logger.info(f"📝 분량 보충: {body_chars(lines):,}자 → {min_chars:,}자 이상 ({attempt + 1}/3)")
        try:
            more, _m = gemini_client.generate(api_key.strip(), _expand_prompt(guide, title, lines, min_chars),
                                              WRITER_MODELS, generation_config={"temperature": 0.7, "maxOutputTokens": 6000},
                                              timeout=60, accept=accept_more)
            add = drop_copied_instructions(
                [l for l in _ai_lines(more.get("more")) if not media_marker(l) and not l.strip().startswith("#")], guide)
            if body_chars(add) > 0:
                lines = _insert_more(lines, add)
        except Exception as e:
            logger.warning(f"분량 보충 실패: {e}")
            if attempt < 2:
                time.sleep(20)                    # 분당 한도(429)면 잠시 뒤 다시
    missing = missing_requirements(title, lines, req)
    if missing:                       # 가이드 필수 사항이 빠졌으면 한 번 더 고쳐 쓰게 한다
        logger.info(f"📝 가이드 필수 사항 보완: {missing}")
        try:
            fixed, _m = gemini_client.generate(api_key.strip(), _repair_prompt(guide, title, lines, missing),
                                               WRITER_MODELS, generation_config={"temperature": 0.4, "maxOutputTokens": 12000},
                                               timeout=40, accept=accept)
            new = _ai_lines(fixed.get("contents"))
            new, more_tags = split_hashtags(new)
            if len(missing_requirements(str(fixed.get("title") or title), new, req)) < len(missing) \
                    and body_chars(new) >= min(body_chars(lines), min_chars):
                lines, title = new, re.sub(r"\s+", " ", str(fixed.get("title") or title)).strip()[:100]
                tags = merge_tags(tags, more_tags)
        except Exception as e:
            logger.warning(f"가이드 필수 사항 보완 실패: {e}")
    lines = drop_banned(lines, words)
    tags = [t for t in tags if not find_banned(t, words)]
    if find_banned(title, words):
        checklist.append(f"⚠️ 제목에 금지 키워드 '{find_banned(title, words)}'가 있어요. 고쳐야 발행됩니다")
    for m in missing_requirements(title, lines, req):
        checklist.append("⚠️ 확인 필요: " + m)
    if not tags:                      # 태그는 꼭 넣는다 (가이드에 없고 AI도 안 줬으면 제목 단어로)
        tags = merge_tags([w for w in re.split(r"[\s,·]+", re.sub(r"[^\w\s가-힣]", " ", title)) if len(w) >= 2])[:10]
    if body_chars(lines) < min_chars:
        checklist.append(f"⚠️ 분량 {body_chars(lines):,}자 — {min_chars:,}자 미달 (AI 사용량 한도일 수 있어요. 잠시 뒤 다시 만들거나 직접 보충해 주세요)")
    lines = drop_copied_instructions(lines, guide)
    lines = order_media(lines, {"사진": len(photo_descs), "영상": n_videos, "클립": len(clip_titles)}, as_written=not keep_order)
    lines = balance_photos(space_paragraphs(_tidy(lines)))     # 문단 사이 빈 줄, 사진 2~4장 묶음을 글 전체에 고르게
    lines = space_media(_tidy(lines))
    lines = disclosure_on_top(lines, req)
    if tags:                          # 원고 맨 끝에 태그 줄 (발행 때도 글 맨 끝에 들어간다)
        lines += ["", " ".join("#" + t for t in tags)]
    return title, lines, tags, checklist


def _tidy(lines: List[str]) -> List[str]:
    """빈 줄 연속 정리, 앞뒤 빈 줄 제거."""
    out: List[str] = []
    for l in lines:
        if not l.strip() and (not out or not out[-1].strip()):
            continue
        out.append(l)
    while out and not out[-1].strip():
        out.pop()
    return out


def prepare_direct(content: str, counts: Dict[str, int]) -> Tuple[List[str], List[str]]:
    """그대로 올리기: 원고는 고치지 않고, 끝의 해시태그 줄만 떼고, 사진 표시가 없으면 문단 사이에 차례로 넣는다."""
    lines = [l.rstrip() for l in (content or "").replace("\r\n", "\n").split("\n")]
    lines, tags = split_hashtags(lines)
    return order_media(lines, counts), tags


# ── 기자단 원고 양식 ──

_MS_TITLE = re.compile(r"^(?:포스팅\s*|글\s*|블로그\s*)?제목\s*[:：-]\s*(.+)$")
_MS_KEYWORD = re.compile(r"^(?:메인\s*|필수\s*)?키워드\s*[:：]\s*(.+)$")
_REP_RES = (re.compile(r"(?:대표\s*(?:사진|이미지)|썸네일)\D{0,8}?(\d{1,2})\s*번"),
            re.compile(r"(?:대표\s*(?:사진|이미지)|썸네일)\s*[:：]?\s*(\d{1,2})\s*$", re.M),
            re.compile(r"(\d{1,2})\s*번\s*(?:사진|이미지)?\s*[을를은는이가]?\s*(?:대표|썸네일)(?:\s*(?:사진|이미지))?\s*(?:로|으로|지정|설정|해|부탁|$)", re.M))


def rep_photo_no(text: str) -> int:
    """가이드·원고의 '대표사진 5번', '5번 사진을 대표로' → 5. 없으면 0."""
    for rx in _REP_RES:
        m = rx.search(text or "")
        if m and int(m.group(1)) > 0:
            return int(m.group(1))
    return 0


_MS_PLACE = re.compile(r"^(?:지도|업체명?|상호명?|매장명?|가게|장소)\s*[:：]\s*(.+)$")
_MS_SECTION = re.compile(r"^(?:서론|도입부?|인트로|본론\s*\d{0,2}|결론|마무리|아웃트로)\s*(?:[:：]\s*(.*))?$")
_MS_IMAGE = re.compile(r"^#?\s*(?:(\d{1,2})\s*번\s*(?:이미지|사진)|(?:이미지|사진)\s*[:：]?\s*(\d{1,2})\s*번?)"
                       r"(?:\s*(?:[-–—:：].*|\(.*\)|\[.*\]))?$")
_MS_BULLET = re.compile(r"^(?:[■□●○◆◇▶▷►•·※✔✅☑★☆\-*]+|\d{1,2}[.)])\s*")
_MS_WRAP = re.compile(r"^[\[(<【〈《「]\s*([^\])>】〉》」]{1,30}?)\s*[\])>】〉》」]\s*[:：-]?\s*(.*)$")


def _ms_norm(line: str) -> str:
    """원고 양식 줄 다듬기: 굵게(**)·앞머리 기호(■, -, 1.)를 떼고 '[제목] 글' → '제목: 글', '[사진1]' → '사진1'."""
    s = re.sub(r"\*\*|__", "", (line or "").strip())
    s = _MS_BULLET.sub("", s).strip()
    m = _MS_WRAP.match(s)
    if m:
        s = f"{m.group(1)}: {m.group(2)}" if m.group(2) else m.group(1)
    return s.strip()


_MS_ORDER = re.compile(r"(해\s*주세요|(?<!안녕)하세요|바랍니다|주시면|드립니다|됩니다|부탁|필수|금지|주의|반드시|넣어|작성|해야|포함|기재|첨부|삽입|글자\s*수|자\s*이상)")


def _ms_prose(s: str) -> bool:
    """지시가 아닌 본문 문장처럼 보이는 줄 (적당히 길고 지시 말투가 없음)."""
    return len(s) >= 25 and not _MS_ORDER.search(s) and not re.match(r"^[^\s:：]{1,12}\s*[:：]", s)


def _ms_section(s: str):
    return _MS_SECTION.match(_ms_norm(s))


def _ms_image(s: str):
    return _MS_IMAGE.match(_ms_norm(s))


_MAP_GENERIC = set("""맛집 카페 추천 후기 리뷰 데이트 놀거리 가볼만한곳 가볼만한 곳 코스 여행 핫플 분위기 연인과 연인 가족 아이와
친구와 특별한 저녁 점심 아침 브런치 디저트 솔직 솔직후기 방문 방문기 내돈내산 체험 체험단 모임 회식 가성비 메뉴 근처 주변 신상 오픈
예약 주차 뷰 뷰맛집 정보 총정리 꿀팁 소개 리스트 베스트 인생 기념일 생일 나들이 산책 숙소 호텔 펜션 식당 레스토랑
술집 이자카야 고깃집 한식 양식 일식 중식 빵집 베이커리 디저트카페 오마카세 웨이팅 줄서는""".split())
_PARTICLE_END = re.compile(r"(과|와|한|의|에서|으로|로|을|를|은|는|도|에|랑|이랑|"
                           r"어요|아요|해요|에요|예요|네요|세요|죠|습니다|니다|었다|았다|했다|왔다|봤다|갔다|"
                           r"기록|방문기|탐방|투어)$")    # 조사·말끝 ('다녀왔어요')은 가게 이름이 아님


def map_queries(title: str, keywords: List[str], place: str = "") -> List[str]:
    """지도 검색어 후보. 상호가 주어지면 그대로, 아니면 제목에서 가게(메뉴) 이름을 뽑아 '지역 가게' → '가게' 순.
    키워드만으로(예: '인왕산 맛집') 찾으면 다른 가게가 잡히므로 쓰지 않는다."""
    if place:
        return [place]
    kw_tokens = [t for k in keywords for t in re.split(r"\s+", k) if t]
    region = " ".join(t for t in kw_tokens if t not in _MAP_GENERIC)[:20]
    def is_region(t: str) -> bool:       # '성수' ⊂ '성수동' 처럼 키워드 지역명과 겹치는 말
        return any(t in k or k in t for k in kw_tokens if len(k) >= 2)

    words = [t for t in re.split(r"[\s,·|/]+", re.sub(r"[\[\](){}<>\"'!?~]", " ", title or "")) if t]
    cands: List[str] = []
    for i, t in enumerate(words):
        if len(t) < 2 or t in _MAP_GENERIC or is_region(t) or _PARTICLE_END.search(t) or t.isdigit():
            continue
        if t.endswith("점") and cands and words[i - 1] == cands[-1]:
            cands[-1] = f"{cands[-1]} {t}"    # '어니언 성수점' 같은 지점명은 붙여서
            continue
        cands.append(t)
    if not cands:
        return []
    store = cands[-1]
    out = [f"{region} {store}".strip(), store]
    return [q for i, q in enumerate(out) if q and q not in out[:i]]


# ── 원고에서 장소 자동 찾기 (내 원고 그대로) ──

_PLACE_LINE = re.compile(r"^[📍📌🏠🏪🍽☕🗺️\s]*(?:상호명?|가게\s*(?:이름|명)?|매장\s*(?:이름|명)?|업체\s*(?:이름|명)?|"
                         r"식당\s*(?:이름)?|카페\s*(?:이름)?|장소|위치|주소|place)\s*[:：]\s*(.+)$", re.I)
_PIN_LINE = re.compile(r"^[📍📌]\s*([^:：]{2,30})$")
_SIDO = "서울|부산|대구|인천|광주|대전|울산|세종|경기|강원|충북|충남|충청북도|충청남도|전북|전남|전라북도|전라남도|경북|경남|경상북도|경상남도|제주"
_ADDR = re.compile(rf"((?:{_SIDO})\S*\s+(?:\S+\s+){{0,3}}?\S+(?:로|길)\s*\d+(?:-\d+)?(?:번길\s*\d+(?:-\d+)?)?)")
_PLACE_HINT = re.compile(r"맛집|카페|식당|레스토랑|술집|베이커리|빵집|브런치|오마카세|고깃집|펜션|호텔|숙소|글램핑|캠핑장|"
                         r"가볼만한|여행|핫플|영업\s*시간|주차|웨이팅|메뉴판|매장|방문|미용실|네일|피부과|병원|헬스|필라테스|공방|키즈카페")


def _clean_place(s: str) -> str:
    s = re.sub(r"\*\*|__|==|\{\{[^:{}]{1,4}:|\}\}", "", s or "")
    s = re.split(r"\s+[-–—|/]\s+|\s*[(（]", s)[0]        # '어니언 성수 (성수역 2번 출구)' → '어니언 성수'
    return re.sub(r"[\"'“”‘’<>\[\]]", "", s).strip()[:30]


def _addr_area(addr: str) -> str:
    """주소에서 지도 검색에 붙일 구·군·시 이름 ('서울 성동구 아차산로 9' → '성동구')."""
    toks = addr.split()
    return next((t for t in toks[1:] if re.fullmatch(r"\S{1,6}(?:구|군)", t)), "") or \
        next((t for t in toks[1:] if re.fullmatch(r"\S{1,6}시", t)), "")


def _title_place(title: str, keywords: Optional[List[str]]) -> List[str]:
    """제목에서 가게 이름 검색어. '홍대 맛집'처럼 지역 이름 하나뿐이면 가게를 알 수 없어 []."""
    regions = re.findall(r"[\[(【]([^\])】]{2,10})[\])】]", title or "")      # '[연남동] 카페 리브레' → 연남동
    q = map_queries(title, list(keywords or []) + regions)
    if not q:
        return []
    store = q[-1]
    words = [t for t in re.split(r"[\s,·|/]+", re.sub(r"[\[\](){}<>\"'!?~]", " ", title or "")) if t]
    others = [t for t in words if len(t) >= 2 and t not in _MAP_GENERIC and not _PARTICLE_END.search(t)
              and t not in store.split()]
    if " " not in store and not store.endswith("점") and not others and not regions:
        return []           # 제목에 이름 같은 말이 하나뿐 (지역인지 가게인지 모름)
    return q


def find_place(title: str, lines: List[str], keywords: Optional[List[str]] = None) -> Dict:
    """원고(제목·본문)에서 지도에 넣을 장소 찾기. 상호·📍 줄 > 주소 > 제목 순.
    반환: {'store','address','queries'(앞에서부터 검색, 마지막이 가게 이름), 'source'}. 못 찾으면 queries 빈 목록."""
    store, address = "", ""
    for l in lines or []:
        s = norm_marker(l)
        if not s or s.startswith("[") or s.startswith("#") or len(s) > 200:
            continue
        m = _PLACE_LINE.match(s)
        if m:
            v = m.group(1).strip()
            key = s[:m.start(1)]
            if re.search(r"주소|위치", key):
                a = _ADDR.search(v)
                if a and not address:
                    address = a.group(1).strip()
                elif re.search(r"주소", key) and not address and re.search(r"(?:로|길)\s*\d", v):
                    address = v[:60]
            elif not store:
                store = _clean_place(v)
            continue
        m = _PIN_LINE.match(s)
        if m and not store:
            v = m.group(1).strip()
            a = _ADDR.search(v)
            if a:
                address = address or a.group(1).strip()
            elif not re.search(r"(?:역|출구)\s*\d|도보|분\s*거리", v):
                store = _clean_place(v)
            continue
        if not address and len(s) <= 120:
            a = _ADDR.search(s)
            if a:
                address = a.group(1).strip()
    area = _addr_area(address) if address else ""
    if store:
        q = [f"{area} {store}" if area and area not in store else "", store]
        source = "store"
    else:
        tq = _title_place(title, keywords)
        text = " ".join([title or ""] + list(keywords or []) + [l for l in (lines or [])[:80]])
        if address:         # 주소만 있으면 제목의 가게 이름을 그 동네에서 찾고, 안 되면 주소로
            q = ([f"{area} {tq[-1]}" if area else tq[0]] if tq else []) + [address]
            source = "address"
        else:
            q = tq if _PLACE_HINT.search(text) else []
            source = "title" if q else ""
    q = [x for i, x in enumerate(q) if x and x not in q[:i]]
    return {"store": store, "address": address, "queries": q, "source": source}


def auto_map_line(title: str, lines: List[str], keywords: Optional[List[str]] = None) -> str:
    """원고에 지도 줄이 없을 때 넣을 [지도(자동):…] 줄. 장소를 못 찾으면 ''."""
    if any(map_marker(l) is not None for l in lines or []):
        return ""
    q = find_place(title, lines, keywords)["queries"]
    joined = ""
    for x in q:          # 60자 안에서 '|'로 잇기
        nxt = f"{joined}|{x}" if joined else x
        if len(nxt) > 60:
            break
        joined = nxt
    return AUTO_MAP.format(joined) if joined else ""


def parse_manuscript(text: str, auto_map: bool = True) -> Optional[Dict]:
    """받은 기자단 원고 → 지시(제목·키워드·대표사진·지도)와 본문. 본문 문장은 한 글자도 바꾸지 않는다.
    '제목:' 줄과 서론 또는 'N번 이미지' 줄이 있어야 이 양식으로 본다. 아니면 None."""
    raw = [l.rstrip() for l in (text or "").replace("\r\n", "\n").split("\n")]
    start = next((i for i, l in enumerate(raw) if _ms_section(l) or _ms_image(l)), None)
    if start is None:
        return None
    title, place, rep, map_needed = "", "", 0, False
    keywords: List[str] = []
    notes: List[str] = []
    want_title = False
    for i, l in enumerate(raw[:start]):
        s = _ms_norm(l)
        if not s:
            continue
        if title and _ms_prose(s):     # 제목 다음 '서론' 표시 없이 바로 시작한 도입 글은 본문
            start = i
            break
        if want_title:                  # '제목' 한 줄 다음 줄이 제목
            title, want_title = re.sub(r"\*\*|__", "", l).strip(), False   # '[성수] 카페' 같은 제목은 다듬지 않음
            continue
        if re.fullmatch(r"(?:포스팅\s*|글\s*|블로그\s*)?제목\s*[:：]?", s):
            want_title = True
            continue
        m = _MS_TITLE.match(s)
        if m:
            title = m.group(1).strip()
            continue
        m = _MS_KEYWORD.match(s)
        if m:
            keywords += [k.strip() for k in re.split(r"[,/]", m.group(1)) if k.strip()]
            continue
        if rep_photo_no(s):
            rep = rep_photo_no(s)
            continue
        m = _MS_PLACE.match(s)
        if m:
            place = m.group(1).strip()[:60]
            if s.startswith("지도"):
                map_needed = True
            continue
        if "지도" in s and re.search(r"넣|첨부|삽입|추가|필수", s):
            map_needed = True
            continue
        notes.append(s)
    if not title and not (rep or map_needed or keywords):
        return None
    body: List[str] = []
    photos: List[int] = []
    for l in raw[start:]:
        s = l.strip()
        m = _ms_section(l)
        if m:
            if m.group(1):              # '서론: 첫 문장…' 은 콜론 뒤 글을 본문으로
                body.append(m.group(1).strip())
            continue
        m = _ms_image(l)
        if m:
            n = int(m.group(1) or m.group(2))
            photos.append(n)
            while body and not body[-1]:
                body.pop()
            body += ["", f"[사진:{n}]", ""] if body else [f"[사진:{n}]", ""]
            continue
        if not s and (not body or not body[-1]):
            continue
        body.append(l if s else "")
    while body and not body[-1]:
        body.pop()
    queries: List[str] = []
    map_auto = ""
    if map_needed:      # 상호를 안 줬으면 본문의 상호·주소, 그다음 제목·키워드로 찾은 검색어들 ('|'로 구분, 앞에서부터 시도)
        queries = [place] if place else (find_place(title, body, keywords)["queries"] or map_queries(title, keywords))
        body += ["", f"[지도:{'|'.join(queries)[:60]}]" if queries else "[지도]"]
    elif auto_map:      # 지도 지시가 없어도 원고에서 가게·주소를 찾으면 지도를 넣는다 (못 찾으면 지도 없이 발행)
        map_auto = AUTO_MAP.format(place) if place else auto_map_line(title, body, keywords)
        if map_auto:
            queries = map_marker(map_auto).split("|")
            body += ["", map_auto]
    if body_chars(body) < 100:         # 본문 문장이 없으면 원고가 아니라 작성 가이드
        return None
    return {"title": title, "lines": body, "tags": merge_tags(keywords), "rep": rep, "photos": photos,
            "map_needed": map_needed, "map_auto": bool(map_auto), "place": place, "map_queries": queries,
            "notes": notes[:10]}


# ── 발행 블록 ──

def space_headings(lines: List[str]) -> List[str]:
    """읽기 좋게: 빈 줄 여러 개는 하나로, 소제목(## · 📍) 앞은 HEADING_GAP_BEFORE줄, 뒤는 HEADING_GAP_AFTER줄."""
    out: List[str] = []
    for l in lines:
        if not l.strip():
            if out and out[-1].strip():
                out.append("")
            continue
        if is_heading(l) or emoji_heading(l):
            while out and not out[-1].strip():
                out.pop()
            if out:
                out.extend([""] * HEADING_GAP_BEFORE)
            out.append(l)
            out.extend([""] * HEADING_GAP_AFTER)
            continue
        out.append(l)
    while out and not out[-1].strip():
        out.pop()
    return out


def _rep_first(lines: List[str], photos: Dict[int, str], rep_photo: str) -> List[str]:
    """대표 사진이 묶음 가운데 있으면 그 묶음 맨 앞으로 (대표 사진은 따로 한 칸, 나머지는 콜라주로 이어지게)."""
    lines = list(lines)
    idx = next((i for i, l in enumerate(lines) if (lambda m: m and m[0] == "사진" and photos.get(m[1]) == rep_photo)(media_marker(l))), None)
    if idx is None:
        return lines
    start = idx
    j = idx - 1
    while j >= 0 and (not lines[j].strip() or (media_marker(lines[j]) or ("",))[0] == "사진"):
        if lines[j].strip():
            start = j
        j -= 1
    if start != idx:
        rep = lines.pop(idx)
        lines.insert(start, rep)
    return lines


def build_blocks(lines: List[str], photos: Dict[int, str], videos: Dict[int, Dict], clips: Dict[int, Dict],
                 rep_photo: str = "", head: Optional[List[str]] = None, foot: Optional[List[str]] = None,
                 group_photos: bool = False) -> List[Dict]:
    """본문 줄 → 에디터 블록. 글은 표기 그대로 'styled' 블록으로, 사진·영상·클립은 각자 블록으로.
    - rep_photo: 대표 사진(썸네일)으로 지정할 사진 경로 → 그 사진이 처음 나오는 블록에 rep=True
    - 대가성 문구 뒤에는 빈 줄 DISCLOSURE_GAP개, 사진·영상과 글 사이에는 빈 줄 MEDIA_GAP개
    - head·foot: 계정의 상단·하단 고정 문구(지도 포함). 상단은 맨 위 대가성 문구 바로 다음, 없으면 글 맨 앞
    - group_photos: 글 없이 연달아 있는 사진(한 묶음)을 콜라주 한 칸으로 (가이드 원고). 대표 사진은 묶음 앞에 따로"""
    lines = space_headings(lines)
    if group_photos and rep_photo:
        lines = _rep_first(lines, photos, rep_photo)
    blocks: List[Dict] = []
    text: List[str] = []
    rep_done = False
    head_block = {"type": "fixed", "review": True, "lines": list(head) + [""]} if head else None
    head_done = head_block is None

    def flush():
        if any(t.strip() for t in text):
            body = text[:]
            while body and not body[-1].strip():
                body.pop()
            b = {"type": "styled", "lines": body}
            if body and is_disclosure(body[-1]):
                b["pad_after"] = DISCLOSURE_GAP        # 대가성 문구로 끝나는 블록 (다음이 인용구·사진)
            blocks.append(b)
        text.clear()

    skip_blank = False
    for l in lines:
        mm = media_marker(l)
        if mm:
            kind, n = mm
            item = {"사진": photos, "영상": videos, "클립": clips}[kind].get(n)
            if not item:
                continue
            flush()
            skip_blank = False
            if kind == "사진" and group_photos and blocks and blocks[-1]["type"] in ("single_image", "collage_images") \
                    and not blocks[-1].get("rep") and item != rep_photo:
                prev = blocks[-1]                      # 바로 앞 사진과 한 묶음 → 콜라주
                blocks[-1] = {"type": "collage_images", "paths": prev.get("paths") or [prev["path"]]}
                blocks[-1]["paths"] = blocks[-1]["paths"] + [item]
            elif kind == "사진":
                b = {"type": "single_image", "path": item}
                if rep_photo and item == rep_photo and not rep_done:
                    b["rep"] = rep_done = True
                blocks.append(b)
            elif kind == "영상" and item.get("link"):        # 클립 크리에이터에 올린 클립 → 클립 카드(링크)
                blocks.append({"type": "oglink", "url": item["link"], "title": item.get("title", "")})
            elif kind == "영상":
                blocks.append({"type": "video", "path": item["path"], "title": item.get("title", "")})
            else:
                blocks.append({"type": "clip", "id": item["id"], "title": item.get("title", "")})
            continue
        if is_quote(l):
            flush()
            skip_blank = False
            blocks.append({"type": "quotation", "lines": [plain_text(quote_text(l))]})
            continue
        if not l.strip() and (skip_blank or not text):
            continue                                   # 블록 맨 앞 빈 줄·대가성 문구 뒤 빈 줄은 아래에서 정해진 수만큼
        skip_blank = False
        text.append(l)
        if is_disclosure(l):
            if not head_done and not blocks and len(text) == 1:   # 공정위 문구가 항상 맨 위
                flush()
                blocks.append(head_block)
                head_done = True
            else:
                text.extend([""] * DISCLOSURE_GAP)
            skip_blank = True
    flush()
    if not head_done:
        blocks.insert(0, head_block)
    if foot:
        blocks.append({"type": "fixed", "review": True, "lines": [""] + list(foot)})

    # 사진·영상·클립과 글 사이 간격
    media = {"single_image", "collage_images", "video", "clip", "oglink"}
    for i, b in enumerate(blocks):
        if b["type"] != "styled":
            continue
        if i > 0 and blocks[i - 1]["type"] in media:
            b["lines"] = [""] * MEDIA_GAP + b["lines"]
        if i + 1 < len(blocks) and blocks[i + 1]["type"] in media:
            b["pad_after"] = max(MEDIA_GAP, b.get("pad_after", 0))
    return blocks


def check_guide_text(text: str) -> str:
    """가이드가 너무 짧거나 비면 사유."""
    t = (text or "").strip()
    if len(t) < 20:
        return "가이드 내용을 20자 이상 넣어 주세요."
    return ""


# ── 내 클립 목록 ──

def list_my_clips(profile, blog_id: str, limit: int = 60) -> List[Dict]:
    """글쓰기 화면의 [내 클립] 패널에서 내 클립 목록 [{id, title, date, thumb}] (최신순)."""
    from playwright.sync_api import sync_playwright
    from browser import launch_naver_context, first_page
    from auth import is_logged_in, check_login_status
    from rich_publisher import RichSmartEditorPublisher
    with sync_playwright() as pw:
        ctx = launch_naver_context(pw, headless=True, profile_dir=profile)
        try:
            page = first_page(ctx)
            if not is_logged_in(ctx) or not check_login_status(page):
                raise RuntimeError(f"'{blog_id}' 계정 로그인이 필요합니다. [로그인] 버튼으로 다시 로그인해 주세요.")
            page.set_viewport_size({"width": 1400, "height": 950})
            pub = RichSmartEditorPublisher(page, blog_id=blog_id)
            page.goto(f"https://blog.naver.com/PostWriteForm.naver?blogId={blog_id}", wait_until="domcontentloaded",
                      timeout=30000)
            page.wait_for_timeout(3000)
            pub._resolve_editor_frame(timeout_sec=20.0)
            pub._dismiss_all_popups()
            f = pub.frame
            f.locator("button.se-moment-toolbar-button").first.click(timeout=8000)
            page.wait_for_timeout(3000)
            js = """() => [...document.querySelectorAll('.se-sidebar-element-moment')].map(e => {
                const a = e.querySelector('a.se-sidebar-moment-reference-link');
                const m = a && (a.getAttribute('href') || '').match(/\\/clip\\/(\\d+)/);
                const img = e.querySelector('img');
                return { id: m ? m[1] : '', title: (e.querySelector('.se-sidebar-moment-info-title') || {}).innerText || '',
                         date: (e.querySelector('.se-sidebar-moment-info-date') || {}).innerText || '',
                         thumb: img ? img.src : '' };
            })"""
            seen: Dict[str, Dict] = {}
            for _ in range(12):
                for c in f.evaluate(js):
                    if c["id"] and c["id"] not in seen:
                        seen[c["id"]] = {k: str(v)[:300] for k, v in c.items()}
                if len(seen) >= limit:
                    break
                grew = f.evaluate("() => { const l = document.querySelector('.se-sidebar-list-moment'); if (!l) return false;"
                                  " const t = l.scrollTop; l.scrollTop += 800; return l.scrollTop > t; }")
                page.wait_for_timeout(1000)
                if not grew:
                    break
            out = list(seen.values())[:limit]
            logger.info(f"🎞 내 클립 {len(out)}개 불러옴 ({blog_id})")
            return out
        finally:
            ctx.close()
