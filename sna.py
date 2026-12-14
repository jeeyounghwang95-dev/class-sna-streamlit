"""학급 관계 네트워크 분석·생성 함수 모음.

streamlit 없이 import해 쓸 수 있다. `python sna.py`를 실행하면 프리셋 3종으로 자체 점검한다.
학생 데이터는 인자와 반환값으로만 오가며, 이 모듈은 아무것도 저장하지 않는다.
"""
from __future__ import annotations

import difflib
import io
import math
import random
import re
import unicodedata
from collections import Counter
from datetime import datetime, timedelta
from itertools import combinations
from statistics import median

import networkx as nx
import pandas as pd

# ── 임계값 ────────────────────────────────────────────────────────────────
FUZZY_CUTOFF = 0.8            # 이름 유사 매칭 후보 기준(difflib)
RELATION_MATCH_RATIO = 0.5    # 셀 속 이름이 명단과 이만큼 일치하면 관계 열
MULTI_NAME_RATIO = 0.3        # 한 셀에 여러 이름이 든 비율이 이보다 크면 그 열만으로 한 질문
DATE_VALUE_RATIO = 0.8        # 값이 날짜 모양인 비율
CONCENTRATION_SHARE = 0.2     # 받은 선택 집중도: 상위 20%
BETWEENNESS_TOP = 0.2         # 제안 규칙: 매개 중심성 상위 20%
RECEIVED_TOP = 0.1            # 제안 규칙: 받은 선택 상위 10%
MIN_LINKED_GROUPS = 2         # 제안 규칙: 연결된 그룹 수
LOUVAIN_SEED = 42
CODE_SEED = 42                # 익명 코드 순서
EXPERIMENT_REPS = 30          # 선택 인원 제한·응답 누락 실험 반복 횟수
STABILITY_SEEDS = 20          # 그룹 탐지 안정성 실험의 seed 개수
STABILITY_CUTOFF = 0.7        # 그룹 일치율 표시 기준
TEAM_RESTARTS = 60            # 모둠 편성: 배치 순서를 바꿔 다시 시도하는 횟수
RESPONSE_GAP = 0.1            # 시점 비교: 응답률 차이 경고 기준
CURRICULUM_THRESHOLDS = {     # 학급교육과정 연결 '예시 기준값'
    "reciprocity": 0.35,
    "cross": 0.20,
    "need_count": 2,
    "need_ratio": 0.10,
    "concentration": 0.50,
}

# ── 공통 이름 ─────────────────────────────────────────────────────────────
ALL_QUESTIONS = "전체 합산"
EDGE_QUESTION = "선택"
NEED = "관계 확인 필요"
MISSING = "미응답"
MISSING_ZERO = "미응답(받은 선택 0)"
NORMAL = "-"
MIX, KEEP = "기존 관계 그룹 섞기", "기존 관계 그룹 유지"
CHECK = "실제 관계는 관찰로 확인이 필요합니다."
METRICS = ["받은 선택", "한 선택", "상호 선택", "매개 중심성"]

NAME_KEYWORDS = ("이름", "성명", "학생")
DATE_KEYWORDS = ("타임스탬프", "timestamp", "날짜", "일시", "제출시간")
EMPTY_ANSWERS = {"", "-", ".", "x", "X", "없음", "없다", "없어요", "없습니다", "모름", "nan", "None"}
SEPARATORS = re.compile(r"[,;/、·\n\r\t]")
DATE_VALUE = re.compile(r"\s*(\d{4}|\d{2})\s*[.\-/년]\s*\d{1,2}\s*[.\-/월]\s*\d{1,2}|\s*\d{1,2}/\d{1,2}/\d{4}")


# ── 4-1. 읽기·열 인식·정규화 ──────────────────────────────────────────────
def _blank(value) -> bool:
    return value is None or (isinstance(value, float) and math.isnan(value))


def norm(value) -> str:
    """공백과 보이지 않는 문자를 없앤 이름. HTML에 끼어들 수 있는 기호도 뺀다."""
    if _blank(value):
        return ""
    text = unicodedata.normalize("NFC", str(value))
    return re.sub(r"[\s​-‏⁠﻿<>\"'&`]", "", text)


def split_names(cell) -> list[str]:
    if _blank(cell):
        return []
    return [n for n in map(norm, SEPARATORS.split(str(cell))) if n not in EMPTY_ANSWERS]


def read_csv_bytes(raw: bytes) -> pd.DataFrame:
    """UTF-8을 먼저 시도하고, 안 되면 엑셀 기본 저장 형식(CP949)으로 읽는다."""
    for encoding in ("utf-8-sig", "cp949"):
        try:
            df = pd.read_csv(io.BytesIO(raw), dtype=str, keep_default_na=False, encoding=encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("글자 인코딩을 읽을 수 없습니다. 'CSV UTF-8' 형식으로 다시 저장해 주세요.")
    df.columns = [str(c).strip() for c in df.columns]
    if df.columns.empty or re.match(r"<(!doctype|html)", df.columns[0], re.I):
        raise ValueError("CSV가 아니라 웹 페이지가 내려왔습니다.")
    df = df.fillna("")
    df = df[(df != "").any(axis=1)].reset_index(drop=True)
    if df.empty:
        raise ValueError("데이터 행이 없습니다.")
    return df


def sheet_csv_url(link: str) -> str:
    """구글 시트 공유 링크 → CSV 내보내기 주소. 형식이 다르면 ValueError."""
    sheet = re.search(r"docs\.google\.com/spreadsheets/(?:u/\d+/)?d/([\w-]{20,})", link)
    if not sheet:
        raise ValueError("구글 시트 공유 링크에서 시트 ID를 찾지 못했습니다.")
    gid = re.search(r"[#?&]gid=(\d+)", link)
    return (f"https://docs.google.com/spreadsheets/d/{sheet[1]}/export?format=csv"
            f"&gid={gid[1] if gid else 0}")


def _is_date_column(col: str, values: list[str]) -> bool:
    if any(k in re.sub(r"\s", "", col).lower() for k in DATE_KEYWORDS):
        return True
    filled = [v for v in values if v.strip()]
    return bool(filled) and sum(bool(DATE_VALUE.match(v)) for v in filled) / len(filled) >= DATE_VALUE_RATIO


def _multi_ratio(cells: list[list[str]]) -> float:
    filled = [c for c in cells if c]
    return sum(len(c) > 1 for c in filled) / len(filled) if filled else 0.0


def _name_column(df: pd.DataFrame, cols: list[str]) -> str | None:
    """이름 열 후보 가운데 한 셀에 한 명씩, 가장 겹치지 않게 적힌 열을 고른다."""
    profiles = {}
    for col in cols:
        cells = [split_names(v) for v in df[col]]
        filled = [tuple(c) for c in cells if c]
        if filled and not all(re.fullmatch(r"[\d.\-]+", c[0]) for c in filled):
            profiles[col] = _multi_ratio(cells) > MULTI_NAME_RATIO, len(set(filled)) / len(filled), len(filled) == len(cells)
    by_keyword = [c for c in profiles if any(k in c for k in NAME_KEYWORDS)]
    if by_keyword:  # '같이 놀고 싶은 학생'처럼 질문에도 키워드가 들어갈 수 있어 값의 모양으로 고른다
        return min(by_keyword, key=lambda c: (profiles[c][0], -profiles[c][1]))
    return next((c for c, (_, unique, full) in profiles.items() if unique == 1 and full), None)


def question_label(cols: list[str], taken=()) -> str:
    label = cols[0]
    if len(cols) > 1:
        label = re.sub(r"[\[(]\s*[\])]", "", re.sub(r"\d+", "", label)).strip(" .-_") or EDGE_QUESTION
    return f"{label} ({cols[0]})" if label in taken or label == ALL_QUESTIONS else label


def group_questions(df: pd.DataFrame, cols: list[str]) -> dict[str, list[str]]:
    """'친구1·친구2', '1지망·2지망'처럼 숫자만 다른 열을 한 질문으로 묶는다."""
    groups: dict[str, list[str]] = {}
    for col in cols:
        multi = _multi_ratio([split_names(v) for v in df[col]]) > MULTI_NAME_RATIO
        key = f"\0{col}" if multi else re.sub(r"[\d\s.\-_()\[\]]+", "", col)
        groups.setdefault(key, []).append(col)
    out: dict[str, list[str]] = {}
    for members in groups.values():
        out[question_label(members, out)] = members
    return out


def detect_columns(df: pd.DataFrame, roster: list[str] | None = None) -> dict:
    cols = list(df.columns)
    lower = {c.lower(): c for c in cols}
    if "from" in lower and "to" in lower:
        used = [lower["from"], lower["to"], lower.get("weight")]
        return {"format": "edges", "name": used[0], "weight": used[2],
                "questions": {EDGE_QUESTION: [used[1]]}, "ignore": [c for c in cols if c not in used]}
    rest = [c for c in cols if not _is_date_column(c, df[c].astype(str).tolist())]
    name = _name_column(df, rest)
    known = set(roster or []) or ({norm(v) for v in df[name]} if name else set())
    relation = []
    for col in rest:
        tokens = [n for v in df[col] for n in split_names(v)]
        if col != name and tokens and sum(t in known for t in tokens) / len(tokens) >= RELATION_MATCH_RATIO:
            relation.append(col)
    return {"format": "survey", "name": name, "weight": None, "questions": group_questions(df, relation),
            "ignore": [c for c in cols if c != name and c not in relation]}


def _rows(df: pd.DataFrame, spec: dict):
    """(응답자, {질문: [선택한 이름]}, 가중치)를 행 순서대로 낸다."""
    weights = [1.0] * len(df)
    if spec.get("weight"):
        weights = pd.to_numeric(df[spec["weight"]], errors="coerce").fillna(1).tolist()
    for record, weight in zip(df.to_dict("records"), weights):
        picks = {q: [n for c in cols for n in split_names(record[c])] for q, cols in spec["questions"].items()}
        yield norm(record[spec["name"]]), picks, weight


def suggest_matches(df: pd.DataFrame, spec: dict, roster: list[str] | None = None) -> list[dict]:
    """기준 명단에 없는 이름과 후보. 후보는 제안일 뿐이라 '적용'은 항상 꺼진 채로 낸다."""
    rows = list(_rows(df, spec))
    known = list(dict.fromkeys(roster or [r for r, _, _ in rows if r]))
    seen = dict.fromkeys(n for r, picks, _ in rows for n in [r, *(x for p in picks.values() for x in p)] if n)
    jamo = {unicodedata.normalize("NFD", k): k for k in known}
    out = []
    for raw in (n for n in seen if n not in set(known)):
        # 세 글자 이름은 한 글자만 틀려도 유사도가 0.67이라, 자모로 푼 비교도 함께 본다
        close = (difflib.get_close_matches(raw, known, n=1, cutoff=FUZZY_CUTOFF)
                 or [jamo[m] for m in difflib.get_close_matches(
                     unicodedata.normalize("NFD", raw), list(jamo), n=1, cutoff=FUZZY_CUTOFF)])
        out.append({"원래 표기": raw, "제안 이름": close[0] if close else None, "적용": False})
    return sorted(out, key=lambda row: row["제안 이름"] is None)  # 확인할 후보가 있는 이름부터


def build_data(df: pd.DataFrame, spec: dict, roster: list[str] | None = None,
               mapping: dict[str, str | None] | None = None) -> dict:
    """원자료를 분석용 구조로 바꾼다. mapping은 {원래 표기: 이름}, 값이 None이면 제외."""
    mapping = mapping or {}
    roster = list(dict.fromkeys(roster or []))
    known = set(roster)
    questions = list(spec["questions"])
    raw: dict[str, dict[str, list]] = {}
    unmatched: dict[str, None] = {}
    resubmitted = blank_names = dropped_weights = 0

    def resolve(name):
        target = mapping.get(name, name)
        if target and known and target not in known:
            unmatched[name] = None
            return None
        return target

    for name, picks, weight in _rows(df, spec):
        if not name:
            blank_names += 1
            continue
        me = resolve(name)
        if not me:
            continue
        if spec["format"] == "survey" and me in raw:
            resubmitted += 1
            del raw[me]  # 다시 제출한 학생은 마지막 응답만 쓴다
        mine = raw.setdefault(me, {q: [] for q in questions})
        if weight <= 0:
            dropped_weights += 1
            continue
        for q, names in picks.items():
            mine[q] += [(t, weight) for n in names if (t := resolve(n))]

    answers: dict[str, dict[str, dict[str, float]]] = {q: {} for q in questions}
    self_picks = duplicates = 0
    for me, by_question in raw.items():
        for q, targets in by_question.items():
            chosen: dict[str, float] = {}
            for target, weight in targets:
                if target == me:
                    self_picks += 1
                elif target in chosen:
                    duplicates += 1
                else:
                    chosen[target] = weight
            answers[q][me] = chosen

    if not roster:  # 명단이 없으면 응답자 + 선택받은 이름이 명단이 된다
        chosen_names = [t for q in questions for c in answers[q].values() for t in c]
        roster = list(dict.fromkeys([*raw, *chosen_names]))
        unmatched = dict.fromkeys(n for n in roster if n not in raw)
    per_question = []
    for q in questions:
        counts = [len(c) for c in answers[q].values()]
        per_question.append({"질문": q, "최소": min(counts, default=0), "중앙값": float(median(counts or [0])),
                             "최대": max(counts, default=0), "빈 응답": counts.count(0)})
    return {
        "roster": roster, "respondents": list(raw), "questions": questions, "answers": answers,
        "quality": {
            "explicit_roster": bool(known), "missing": [n for n in roster if n not in raw],
            "unmatched": list(unmatched), "per_question": per_question, "self_picks": self_picks,
            "duplicates": duplicates, "resubmitted": resubmitted, "blank_names": blank_names,
            "dropped_weights": dropped_weights,
        },
    }


def make_codes(*rosters, seed: int = CODE_SEED) -> dict[str, str]:
    """이름 → S01… 1차 명단부터 번호를 매기므로 2차 데이터가 붙어도 1차 코드는 그대로다."""
    rng, codes = random.Random(seed), {}
    for roster in rosters:
        fresh = sorted(set(roster) - set(codes))
        rng.shuffle(fresh)
        for name in fresh:
            codes[name] = f"S{len(codes) + 1:02d}"
    return codes


def recode_frame(df: pd.DataFrame, spec: dict, label) -> pd.DataFrame:
    """원자료의 이름 칸을 label로 바꾼 사본(익명 모드 다운로드용)."""
    out = df.copy()
    for col in [spec["name"], *(c for cols in spec["questions"].values() for c in cols)]:
        out[col] = [", ".join(label(n) for n in split_names(v)) for v in df[col]]
    return out


def to_csv_bytes(df: pd.DataFrame) -> bytes:
    """엑셀에서 한글이 깨지지 않는 CSV. 수식으로 실행될 수 있는 셀은 앞에 '를 붙인다."""
    def safe(value):
        return f"'{value}" if isinstance(value, str) and re.match(r"[=+@]|-.", value) else value
    return df.apply(lambda col: col.map(safe)).to_csv(index=False).encode("utf-8-sig")


# ── 4-2. 지표 / 4-3. 상태 판정 ────────────────────────────────────────────
def _asked(data: dict, question: str) -> list[str]:
    return data["questions"] if question == ALL_QUESTIONS else [question]


def build_graph(data: dict, question: str = ALL_QUESTIONS) -> nx.DiGraph:
    G = nx.DiGraph()
    G.add_nodes_from(data["roster"])
    for q in _asked(data, question):
        for a, chosen in data["answers"][q].items():
            for b, weight in chosen.items():
                G.add_edge(a, b, weight=G.get_edge_data(a, b, {"weight": 0})["weight"] + weight)
    return G


def detect_groups(G: nx.DiGraph, seed: int = LOUVAIN_SEED) -> dict[str, int]:
    """이름 → 그룹 번호(큰 그룹부터 1). 문자열 집합의 순서에 흔들리지 않게 정수 노드로 계산한다."""
    names = list(G)
    index = {n: i for i, n in enumerate(names)}
    U = nx.Graph()
    U.add_nodes_from(range(len(names)))
    for a, b, weight in G.edges(data="weight"):
        i, j = index[a], index[b]
        U.add_edge(i, j, weight=U.get_edge_data(i, j, {"weight": 0})["weight"] + weight)
    parts = nx.community.louvain_communities(U, weight="weight", seed=seed) if U.size() else [{i} for i in U]
    parts = sorted(map(sorted, parts), key=lambda p: (-len(p), p[0]))
    numbered = {names[i]: k for k, part in enumerate(parts, 1) for i in part}
    return {n: numbered[n] for n in names}


def status_of(responded: bool, received: int) -> str:
    if not responded:
        return MISSING if received else MISSING_ZERO
    return NORMAL if received else NEED


def analyze(data: dict, question: str = ALL_QUESTIONS) -> dict:
    G = build_graph(data, question)
    n, respondents = len(G), set(data["respondents"])
    groups = detect_groups(G)
    between = nx.betweenness_centrality(G, normalized=True)
    table = pd.DataFrame([{
        "학생": s,
        "받은 선택": G.in_degree(s),
        "한 선택": G.out_degree(s),
        "상호 선택": sum(G.has_edge(t, s) for t in G.successors(s)),
        "매개 중심성": round(between[s], 3),
        "그룹": groups[s],
        "상태": status_of(s in respondents, G.in_degree(s)),
    } for s in G]).set_index("학생")
    edges = G.number_of_edges()
    top = table["받은 선택"].nlargest(math.ceil(n * CONCENTRATION_SHARE)).sum()
    need = int((table["상태"] == NEED).sum())
    return {
        "question": question, "G": G, "table": table, "metrics": {
            "n": n, "respondents": len(respondents), "response_rate": len(respondents) / n,
            "reciprocity": nx.reciprocity(G) if edges else 0.0,
            "n_groups": sum(size > 1 for size in Counter(groups.values()).values()),
            "cross": sum(groups[a] != groups[b] for a, b in G.edges) / edges if edges else 0.0,
            "concentration": float(top) / edges if edges else 0.0,
            "need": need, "need_ratio": need / n,
            "missing": n - len(respondents), "density": nx.density(G), "edges": edges,
        },
    }


# ── 4-4. 규칙 기반 문장 ───────────────────────────────────────────────────
def _in_top(values: pd.Series, name: str, share: float) -> bool:
    """동점자까지 모두 상위 share 안에 들 때만 참. 전원이 동점이면 아무도 해당하지 않는다."""
    mine = values[name]
    return mine > 0 and int((values >= mine).sum()) <= math.ceil(len(values) * share)


def rank_of(values: pd.Series, name: str) -> int:
    return int((values > values[name]).sum()) + 1


def suggestions(result: dict, name: str, label=str) -> list[dict[str, str]]:
    """해당하는 규칙을 모두 적용한 [{'근거', '제안'}]. label은 이름을 표시용으로 바꾸는 함수."""
    table, G = result["table"], result["G"]
    row, n = table.loc[name], len(table)
    received, sent, mutual = int(row["받은 선택"]), int(row["한 선택"]), int(row["상호 선택"])
    out = []

    def add(evidence, text):
        out.append({"근거": evidence, "제안": f"{text} {CHECK}"})

    if row["상태"].startswith(MISSING):
        add(f"응답 없음, 받은 선택 {received}명", "재조사나 관찰로 관계를 확인해 볼 수 있습니다.")
    elif sent == 0:
        add(f"받은 선택 {received}명, 한 선택 0명", "선택한 친구가 없는 응답이므로 면담이나 관찰로 이유를 확인해 볼 수 있습니다.")
    elif received == 0:
        friends = ", ".join(sorted(label(f) for f in G.successors(name)))
        add(f"받은 선택 0명, 한 선택 {sent}명", f"선택한 친구({friends})와 같은 모둠에 배치하는 방법을 고려해 볼 수 있습니다.")
    elif mutual == 0:
        add(f"받은 선택 {received}명, 한 선택 {sent}명, 상호 선택 0명",
            "선택 방향이 서로 엇갈립니다. 상호작용 기회를 관찰해 볼 수 있습니다.")

    linked = {table.at[f, "그룹"] for f in friends_of(G, name)}
    if len(linked) >= MIN_LINKED_GROUPS and _in_top(table["매개 중심성"], name, BETWEENNESS_TOP):
        add(f"매개 중심성 {row['매개 중심성']:.3f}({n}명 중 {rank_of(table['매개 중심성'], name)}위), 연결된 그룹 {len(linked)}개",
            "그룹 간 연결 활동에서 역할을 맡기는 방법을 고려해 볼 수 있습니다.")
    if _in_top(table["받은 선택"], name, RECEIVED_TOP):
        add(f"받은 선택 {received}명({n}명 중 {rank_of(table['받은 선택'], name)}위)",
            "관계 쏠림이 있을 수 있어 역할 순환이나 다양한 짝 활동을 고려해 볼 수 있습니다.")
    if not out:
        add(f"받은 선택 {received}명, 한 선택 {sent}명, 상호 선택 {mutual}명",
            "특이 패턴이 없습니다. 일상 관찰을 유지합니다.")
    return out


def status_reason(row) -> str:
    received, sent = int(row["받은 선택"]), int(row["한 선택"])
    if row["상태"] == NEED:
        return f"응답은 했고(한 선택 {sent}명) 받은 선택이 0명입니다."
    tail = "한 선택은 알 수 없습니다." if received else "관계가 없는 것인지 응답이 빠진 것인지 구분할 수 없습니다."
    return f"응답 행이 없고 받은 선택이 {received}명입니다. {tail}"


def class_notes(metrics: dict, th: dict = CURRICULUM_THRESHOLDS) -> list[str]:
    """학급 지표 해석. 문장마다 근거 수치와 관찰 확인 문구를 붙인다."""
    m = metrics

    def versus(value, limit):
        return f"예시 기준 {limit:.2f}" + ("보다 낮습니다." if value < limit else " 이상입니다.")

    return [f"{text} {CHECK}" for text in (
        f"상호 선택 비율 {m['reciprocity']:.2f}: 전체 선택 {m['edges']}건 가운데 서로 선택한 비율이며, {versus(m['reciprocity'], th['reciprocity'])}",
        f"그룹 간 선택 비율 {m['cross']:.2f}: 그룹 {m['n_groups']}개 사이를 오간 선택의 비율이며, {versus(m['cross'], th['cross'])}",
        f"받은 선택 집중도 {m['concentration']:.2f}: 받은 선택 상위 20% 학생에게 모인 비율이며, {versus(m['concentration'], th['concentration'])}",
        f"{NEED} {m['need']}명, {MISSING} {m['missing']}명(응답률 {m['response_rate']:.0%}): 미응답은 관계가 없다는 뜻이 아닙니다.",
    )]


# ── 4-5. 모둠 편성 ────────────────────────────────────────────────────────
def friends_of(G: nx.DiGraph, name: str) -> list[str]:
    """선택했거나 선택받은 학생. 순서가 늘 같도록 set 대신 목록으로 낸다."""
    return list(dict.fromkeys([*G.successors(name), *G.predecessors(name)]))


def _place(result: dict, caps: list[int], sign: int, bad: dict[str, set], rng: random.Random) -> list[list[str]]:
    table, G = result["table"], result["G"]
    group = table["그룹"].to_dict()
    every = range(len(caps))
    teams: list[list[str]] = [[] for _ in caps]
    placed = set()

    def clash(name, t):
        return bool(bad[name].intersection(teams[t]))

    def fits(name, t, seats=1):
        return len(teams[t]) + seats <= caps[t] and not clash(name, t)

    def score(name, t):
        return sign * sum(group[m] == group[name] for m in teams[t]), len(teams[t]), rng.random()

    def put(name, t):
        teams[t].append(name)
        placed.add(name)

    need = [s for s in table.index if table.at[s, "상태"] == NEED]
    rng.shuffle(need)
    for s in need:  # ① 연결된 친구가 이미 있는 모둠, 없으면 친구 한 명과 함께 새 자리
        friends = friends_of(G, s)
        spots = [t for t in every if fits(s, t) and any(f in teams[t] for f in friends)]
        if spots:
            put(s, min(spots, key=lambda t: score(s, t)))
            continue
        pairs = [(f, t) for f in friends if f not in placed and f not in bad[s]
                 for t in every if fits(s, t, 2) and fits(f, t, 2)]
        if pairs:
            f, t = min(pairs, key=lambda p: (sign * (group[p[0]] == group[s]), score(s, p[1])))
            put(s, t)
            put(f, t)

    rest = [s for s in table.index if s not in placed]
    rng.shuffle(rest)
    order = sorted(set(group.values()))
    rng.shuffle(order)
    rest.sort(key=lambda s: order.index(group[s]))
    for s in rest:  # ② 같은 그룹 비율과 모둠 크기를 함께 보되 ③ 금지 쌍이 있는 모둠은 건너뛴다
        open_teams = [t for t in every if fits(s, t)]
        if open_teams:
            put(s, min(open_teams, key=lambda t: score(s, t)))
        else:  # 자리가 남은 모둠에 모두 금지 쌍이 있으면 정원을 넘겨서라도 분리한다
            put(s, min([t for t in every if not clash(s, t)] or every, key=lambda t: len(teams[t])))
    return teams


def make_teams(result: dict, n_teams: int, mode: str = MIX, forbidden=(), seed: int = 42) -> dict[str, int]:
    """탐욕 배치를 순서를 바꿔 여러 번 해 보고, 조건을 가장 잘 지킨 결과를 {이름: 모둠 번호}로 낸다."""
    table, G = result["table"], result["G"]
    n = len(table)
    n_teams = max(1, min(int(n_teams), n))
    caps = [n // n_teams + (t < n % n_teams) for t in range(n_teams)]
    sign = 1 if mode == MIX else -1
    bad: dict[str, set] = {s: set() for s in table.index}
    for a, b in forbidden:
        bad[a].add(b)
        bad[b].add(a)
    need = {s for s in table.index if table.at[s, "상태"] == NEED}
    group, rng, best = table["그룹"].to_dict(), random.Random(seed), None
    for _ in range(TEAM_RESTARTS):
        teams = _place(result, caps, sign, bad, rng)
        sizes = [len(t) for t in teams]
        cost = (
            sum(b in bad[a] for t in teams for a, b in combinations(t, 2)),
            sum(not set(friends_of(G, s)).intersection(t) for t in teams for s in t if s in need),
            max(0, max(sizes) - min(sizes) - 1),
            sign * sum(group[a] == group[b] for t in teams for a, b in combinations(t, 2)),
        )
        if best is None or cost < best[0]:
            best = cost, teams
    return {s: t for t, members in enumerate(best[1], 1) for s in members}


def team_report(result: dict, assign: dict[str, int], n_teams: int, forbidden=(), label=str) -> dict:
    """모둠 통계. 교사가 직접 옮긴 배치에도 그대로 쓴다."""
    table, G = result["table"], result["G"]
    group = table["그룹"].to_dict()
    teams = {t: [s for s in table.index if assign.get(s) == t] for t in range(1, n_teams + 1)}
    rows, needs, issues = [], [], []
    for t, members in teams.items():
        pairs = list(combinations(members, 2))
        rows.append({
            "모둠": t, "인원": len(members), "구성원": ", ".join(sorted(map(label, members))),
            "모둠 안 선택 수": G.subgraph(members).number_of_edges(),
            "같은 그룹 쌍(%)": round(100 * sum(group[a] == group[b] for a, b in pairs) / len(pairs)) if pairs else 0,
        })
    for a, b in forbidden:
        if assign.get(a) and assign.get(a) == assign.get(b):
            issues.append(f"함께 두지 않을 쌍 {label(a)} ↔ {label(b)}: 모둠 {assign[a]}에 함께 있습니다.")
    for s in table.index[table["상태"] == NEED]:
        team, friends = assign.get(s), friends_of(G, s)
        mates = sorted(label(f) for f in friends if team and assign.get(f) == team)
        needs.append({"학생": s, "모둠": team, "연결된 친구 있음": bool(mates), "모둠 안 연결된 친구": ", ".join(mates) or "-"})
        if not mates:
            why = f"연결된 친구 {len(friends)}명이 다른 모둠에 있습니다" if friends else "선택한 친구가 없는 응답입니다"
            issues.append(f"{NEED} 학생 {label(s)}: 모둠 안에 연결된 친구가 0명입니다({why}).")
    sizes = [len(m) for m in teams.values()]
    if max(sizes) - min(sizes) > 1:
        issues.append(f"모둠 인원 차이가 {max(sizes) - min(sizes)}명입니다(최소 {min(sizes)}명, 최대 {max(sizes)}명).")
    unplaced = sorted(label(s) for s in table.index if not assign.get(s))
    if unplaced:
        issues.append(f"모둠이 정해지지 않은 학생 {len(unplaced)}명: {', '.join(unplaced)}")
    return {"teams": pd.DataFrame(rows), "needs": pd.DataFrame(needs), "issues": issues}


# ── 4-6. 시점 비교 ────────────────────────────────────────────────────────
def compare_warnings(data1: dict, data2: dict) -> list[str]:
    out = []
    if set(data1["questions"]) != set(data2["questions"]):
        out.append(f"두 시점의 질문이 다릅니다. 1차: {', '.join(data1['questions'])} / 2차: {', '.join(data2['questions'])}")
    k1, k2 = max_choices(data1), max_choices(data2)
    if k1 != k2:
        out.append(f"1인당 최대 선택 수가 다릅니다(1차 {k1}명, 2차 {k2}명). 선택 인원이 다르면 지표 변화를 그대로 비교하기 어렵습니다.")
    r1, r2 = (len(d["respondents"]) / len(d["roster"]) for d in (data1, data2))
    if abs(r1 - r2) >= RESPONSE_GAP:
        out.append(f"응답률 차이가 큽니다(1차 {r1:.0%}, 2차 {r2:.0%}). 끊긴 선택이나 새 선택에 응답 누락이 섞여 있을 수 있습니다.")
    return out


def _status_change(before: str, after: str) -> str:
    if before == NEED:
        return {NEED: "유지", MISSING_ZERO: "판단 보류(2차 미응답)"}.get(after, "해소")
    if after == NEED:
        return "신규(1차 미응답)" if before == MISSING_ZERO else "신규"
    return NORMAL


def compare(first: dict, second: dict) -> dict:
    """두 시점에 모두 있는 학생끼리 비교한다. 그룹은 번호가 아니라 '같은 그룹이던 쌍'으로 본다."""
    t1, t2 = first["table"], second["table"]
    common = [s for s in t1.index if s in t2.index]
    shared = set(common)
    e1, e2 = ([e for e in r["G"].edges if shared.issuperset(e)] for r in (first, second))
    s1, s2 = set(e1), set(e2)

    def mates(table):
        return {s: {o for o in common if o != s and table.at[o, "그룹"] == table.at[s, "그룹"]} for s in common}

    m1, m2 = mates(t1), mates(t2)
    rows = []
    for s in common:
        row = {"학생": s}
        for metric in ("받은 선택", "상호 선택"):
            before, after = int(t1.at[s, metric]), int(t2.at[s, metric])
            row |= {f"{metric} 1차": before, f"{metric} 2차": after, f"{metric} 증감": after - before}
        rows.append(row | {
            "상태 변화": _status_change(t1.at[s, "상태"], t2.at[s, "상태"]),
            "같은 그룹 유지": len(m1[s] & m2[s]), "같은 그룹 새로": len(m2[s] - m1[s]), "같은 그룹 떠남": len(m1[s] - m2[s]),
        })
    pairs = sum(map(len, m1.values())) // 2
    kept_pairs = sum(len(m1[s] & m2[s]) for s in common) // 2
    return {
        "common": common, "only1": [s for s in t1.index if s not in shared], "only2": [s for s in t2.index if s not in shared],
        "kept": [e for e in e1 if e in s2], "lost": [e for e in e1 if e not in s2], "new": [e for e in e2 if e not in s1],
        "students": pd.DataFrame(rows), "pairs": pairs, "kept_pairs": kept_pairs,
        "pair_ratio": kept_pairs / pairs if pairs else None,
    }


# ── 4-7. 한계·편향 실험 ───────────────────────────────────────────────────
def _received(data, question, choose=lambda names: names, absent=frozenset()) -> dict[str, int]:
    choosers: dict[str, set] = {s: set() for s in data["roster"]}
    for q in _asked(data, question):
        for me, chosen in data["answers"][q].items():
            if me not in absent:
                for target in choose(list(chosen)):
                    choosers[target].add(me)
    return {s: len(c) for s, c in choosers.items()}


def _summarize_runs(data, question, runs) -> pd.DataFrame:
    """runs: [(받은 선택, 그 반복에서 응답한 학생)]. 응답이 빠진 반복은 판정 비율의 분모에서도 뺀다."""
    respondents, base = set(data["respondents"]), _received(data, question)

    def rank(received, s):
        return 1 + sum(v > received[s] for v in received.values())

    rows = []
    for s in data["roster"]:
        judged = [received[s] == 0 for received, present in runs if s in present]
        ranks = [rank(received, s) for received, _ in runs]
        rows.append({
            "학생": s, "현재 상태": status_of(s in respondents, base[s]),
            "판정 비율(%)": round(100 * sum(judged) / len(judged), 1) if judged else None,
            "현재 순위": rank(base, s), "순위 최소": min(ranks), "순위 최대": max(ranks),
        })
    return pd.DataFrame(rows).sort_values("판정 비율(%)", ascending=False, kind="stable").reset_index(drop=True)


def max_choices(data: dict, question: str = ALL_QUESTIONS) -> int:
    return max((len(c) for q in _asked(data, question) for c in data["answers"][q].values()), default=0)


def experiment_choice_limit(data, question, k: int, seed: int = 42, reps: int = EXPERIMENT_REPS) -> pd.DataFrame:
    """응답자마다 선택한 이름 중 무작위 k개만 남긴다(체크박스 순서는 선호 순서가 아니므로 앞에서 자르지 않음)."""
    rng, present = random.Random(seed), set(data["respondents"])
    runs = [(_received(data, question, lambda names: rng.sample(names, min(k, len(names)))), present) for _ in range(reps)]
    return _summarize_runs(data, question, runs)


def experiment_nonresponse(data, question, m: int, seed: int = 42, reps: int = EXPERIMENT_REPS) -> pd.DataFrame:
    """응답자 m명을 무작위로 빼는 과정을 반복한다."""
    rng, respondents = random.Random(seed), data["respondents"]
    runs = []
    for _ in range(reps):
        absent = set(rng.sample(respondents, min(m, len(respondents))))
        runs.append((_received(data, question, absent=absent), set(respondents) - absent))
    return _summarize_runs(data, question, runs)


def experiment_group_stability(result: dict, seeds: int = STABILITY_SEEDS) -> pd.DataFrame:
    """seed를 바꿔 가며, 절반 넘게 같은 그룹이 된 친구들과 매번 얼마나 겹치는지(합집합 대비 교집합) 평균 낸다."""
    G = result["G"]
    runs = [detect_groups(G, seed) for seed in range(seeds)]
    rows = []
    for s in G:
        mates = [{o for o in G if o != s and run[o] == run[s]} for run in runs]
        counts = Counter(o for m in mates for o in m)
        core = {o for o, c in counts.items() if c > seeds / 2}
        agree = sum(len(core & m) / len(core | m) if core | m else 1 for m in mates) / seeds
        rows.append({"학생": s, "현재 그룹": result["table"].at[s, "그룹"], "자주 같은 그룹인 친구 수": len(core),
                     "일치율(%)": round(100 * agree, 1), "기준 미만": agree < STABILITY_CUTOFF})
    return pd.DataFrame(rows).sort_values("일치율(%)", kind="stable").reset_index(drop=True)


def experiment_questions(results: dict[str, dict]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """질문별 학급 지표와, 질문에 따라 상태가 달라지는 학생."""
    names = [("상호 선택 비율", "reciprocity"), ("그룹 수", "n_groups"), ("그룹 간 선택 비율", "cross"),
             ("받은 선택 집중도", "concentration"), ("관계 확인 필요 학생 수", "need"), ("밀도", "density")]
    metrics = pd.DataFrame([{"지표": label, **{q: round(float(r["metrics"][key]), 3) for q, r in results.items()}}
                            for label, key in names])
    status = pd.DataFrame({q: r["table"]["상태"] for q, r in results.items()})
    changed = status[status.nunique(axis=1) > 1]
    return metrics, changed.rename_axis("학생").reset_index()


# ── 4-8. 학급교육과정 연결 ────────────────────────────────────────────────
def curriculum(metrics: dict, th: dict = CURRICULUM_THRESHOLDS) -> list[dict[str, str]]:
    m = metrics
    rules = [
        (m["reciprocity"] < th["reciprocity"], f"상호 선택 비율={m['reciprocity']:.2f} (기준 {th['reciprocity']:.2f} 미만)",
         "상호 신뢰 관계 형성", "짝 활동 구조화, 역할 분담 협력학습", "학급 공동 프로젝트"),
        (m["cross"] < th["cross"], f"그룹 간 선택 비율={m['cross']:.2f} (기준 {th['cross']:.2f} 미만)",
         "그룹 간 교류 확대", "모둠 재편성, 직소 학습", "그룹 혼합 소모임, 학급 행사"),
        (m["need"] >= th["need_count"] or (m["need"] > 0 and m["need_ratio"] >= th["need_ratio"]),
         f"관계 확인 필요={m['need']}명, {m['need_ratio']:.0%} (기준 {th['need_count']}명·{th['need_ratio']:.0%} 이상)",
         "관계 형성 지원", "역할 기반 모둠, 강점 발표", "또래 멘토링, 관심사 소모임"),
        (m["concentration"] >= th["concentration"], f"받은 선택 집중도={m['concentration']:.2f} (기준 {th['concentration']:.2f} 이상)",
         "관계 쏠림 완화", "역할 순환, 무작위 짝", "학급 자치 역할 순환"),
    ]
    hits = [rule[1:] for rule in rules if rule[0]] or [(
        f"상호 선택 비율={m['reciprocity']:.2f}, 그룹 간 선택 비율={m['cross']:.2f}, "
        f"관계 확인 필요={m['need']}명, 받은 선택 집중도={m['concentration']:.2f}", "현재 관계 유지·관찰", "-", "-")]
    return [{"진단 근거": why, "중점과제 후보": goal, "교과 수업 활동": lesson, "창체·특색 활동": extra,
             "재측정 시점": "활동 시작 4~8주 후", "교사 메모": ""} for why, goal, lesson, extra in hits]


# ── 4-9. 가상 데이터 생성기 ───────────────────────────────────────────────
SURNAMES = "김 이 박 최 정 강 조 윤 장 임 한 오 서 신 권 황 안 송 류 홍".split()
GIVEN_NAMES = ("민준 서연 도윤 지우 하준 서윤 은우 하은 시우 지아 주원 수아 지호 나은 건우 다은 현우 채원 준서 예린 "
               "유준 소율 승우 아린 태윤 유나 민재 지안 재윤 시아 정우 예나 규민 라온 해솔 가온 보라 이든 세아 로운").split()
VIRTUAL_QUESTIONS = ["모둠 활동을 함께 하고 싶은 친구", "쉬는 시간을 함께 보내고 싶은 친구"]
DEFAULTS = dict(n=28, groups=4, need=2, k=3, p_in=0.75, skew=0.3, response_rate=1.0, n_questions=1, seed=42)
Q2_IN_GROUP_FACTOR = 0.5      # 질문 2의 그룹 내 선택 확률 = 질문 1 × 이 값
DRIFT_RATE = 0.12             # 2차: (서로 선택한 사이를 뺀) 선택이 무작위로 바뀌는 비율
BRIDGE_RATE = 0.40            # 2차: 그룹 안 선택이 다른 그룹으로 옮겨 가는 비율(개입 효과)
PRESETS = {
    "기본 학급": dict(DEFAULTS, n_questions=2),
    "그룹이 분절된 학급": dict(DEFAULTS, p_in=0.95),
    "3월/7월 쌍": dict(DEFAULTS, pair=True),
}


class _Simulator:
    """한 학급의 숨은 구조(그룹, 선택이 쏠리는 정도)를 들고 응답을 만들어 낸다."""

    def __init__(self, n, groups, need, k, p_in, skew, response_rate, n_questions, seed):
        self.rng = rng = random.Random(seed)
        self.k, self.p_in = k, p_in
        self.names = rng.sample([s + g for s in SURNAMES for g in GIVEN_NAMES], n)
        self.group = {s: i % groups for i, s in enumerate(self.names)}
        self.need = rng.sample(self.names, need)
        self.weight = {s: math.exp(2 * skew * rng.gauss(0, 1)) for s in self.names}
        others = [s for s in self.names if s not in self.need]
        absent = rng.sample(others, min(len(others), n - round(n * response_rate)))
        self.respondents = [s for s in self.names if s not in absent]
        self.answers = {}
        for i, q in enumerate(VIRTUAL_QUESTIONS[:n_questions]):
            picks = {me: self._picks(me, p_in * Q2_IN_GROUP_FACTOR if i else p_in) for me in self.respondents}
            if i == 0:
                self._cover(picks)
            self.answers[q] = picks

    def _pick(self, me, chosen, inside: bool):
        pool = [s for s in self.names if s != me and s not in chosen and s not in self.need]
        near = [s for s in pool if (self.group[s] == self.group[me]) == inside] or pool
        return self.rng.choices(near, [self.weight[s] for s in near])[0]

    def _picks(self, me, p_in):
        chosen = []
        for _ in range(self.k):
            chosen.append(self._pick(me, chosen, self.rng.random() < p_in))
        return chosen

    def _swap_in(self, picks, target, givers):
        """givers 중 한 명이 이미 여러 번 선택받은 친구 대신 target을 고르게 한다."""
        counts = Counter(t for chosen in picks.values() for t in chosen)
        for me in givers:
            if me != target and me in picks and target not in picks[me]:
                spare = max(picks[me], key=lambda t: counts[t])
                if counts[spare] >= 2:
                    picks[me][picks[me].index(spare)] = target
                    return

    def _cover(self, picks):
        """정해진 학생 말고는 받은 선택이 0이 되지 않게 한다. 총 선택 수가 모자라면 남을 수 있다."""
        for s in self.names:
            if s not in self.need and not any(s in chosen for chosen in picks.values()):
                givers = self.rng.sample(self.respondents, len(self.respondents))
                self._swap_in(picks, s, sorted(givers, key=lambda g: self.group[g] != self.group[s]))

    def intervene(self):
        """2차 시점: 무작위 변동 + 그룹 간 선택 증가 + '관계 확인 필요' 학생이 1~2명에게 선택받음.

        서로 선택한 사이는 그대로 둔다. 무작위로 끊으면 개입 뒤에 상호 선택 비율이 떨어지는 어색한 자료가 된다."""
        for picks in self.answers.values():
            for me, chosen in picks.items():
                for i, target in enumerate(chosen):
                    u = self.rng.random()
                    if me in picks.get(target, []):
                        continue
                    if u < BRIDGE_RATE and self.group[target] == self.group[me]:
                        chosen[i] = self._pick(me, chosen, inside=False)
                    elif BRIDGE_RATE <= u < BRIDGE_RATE + DRIFT_RATE:
                        chosen[i] = self._pick(me, chosen, self.rng.random() < self.p_in)
            for s in self.need:
                others = self.rng.sample(self.respondents, len(self.respondents))
                for _ in range(self.rng.choice([1, 2])):
                    self._swap_in(picks, s, [*picks[s], *others])  # 자신이 선택했던 친구부터

    def frame(self, month: int) -> pd.DataFrame:
        """구글 설문 응답 시트 모양. 선택한 이름은 체크박스 응답처럼 명단 순서로 적는다."""
        order = {s: i for i, s in enumerate(self.names)}
        when = datetime(2026, month, 16, 9, 0, 0)
        rows = []
        for me in self.rng.sample(self.respondents, len(self.respondents)):
            when += timedelta(seconds=self.rng.randint(5, 40))
            rows.append({"타임스탬프": f"{when.year}. {when.month}. {when.day} 오전 {when.hour}:{when:%M:%S}", "이름": me,
                         **{q: ", ".join(sorted(p[me], key=order.get)) for q, p in self.answers.items()}})
        return pd.DataFrame(rows)


def generate_class(**params) -> tuple[pd.DataFrame, list[str]]:
    """가상 학급 하나. (설문 응답 표, 학급 명단)"""
    sim = _Simulator(**{**DEFAULTS, **params})
    return sim.frame(3), sorted(sim.names)


def generate_pair(**params) -> tuple[pd.DataFrame, pd.DataFrame, list[str]]:
    """같은 학급의 3월·7월 표. 3월 표는 같은 값으로 부른 generate_class와 똑같다."""
    sim = _Simulator(**{**DEFAULTS, **params})
    march = sim.frame(3)
    sim.intervene()
    return march, sim.frame(7), sorted(sim.names)


def make_preset(name: str) -> tuple[list[pd.DataFrame], list[str]]:
    params = dict(PRESETS[name])
    *frames, roster = (generate_pair if params.pop("pair", False) else generate_class)(**params)
    return frames, roster


# ── 자체 점검 ─────────────────────────────────────────────────────────────
def _self_check() -> None:
    import hashlib
    import time

    digest = hashlib.sha256()
    assert len(set(SURNAMES)) == 20 and len(set(GIVEN_NAMES)) == 40

    def load(df, roster=None):
        df = read_csv_bytes(to_csv_bytes(df))  # 실제 업로드와 같은 경로
        return build_data(df, detect_columns(df, roster), roster)

    for preset in PRESETS:
        started = time.perf_counter()
        frames, roster = make_preset(preset)
        datas = [load(f, roster) for f in frames]
        results = [analyze(d) for d in datas]
        first = results[0]
        table, m = first["table"], first["metrics"]
        analyzed = time.perf_counter() - started
        assert m["n"] == 28 and m["response_rate"] == 1 and m["need"] == 2, m
        assert analyzed < 3
        assert table.equals(analyze(datas[0])["table"])

        for s in table.index:
            found = suggestions(first, s)
            assert found and all(re.search(r"\d", f["근거"]) and f["제안"].endswith(CHECK) for f in found)
        assert all(re.search(r"\d", note) and note.endswith(CHECK) for note in class_notes(m))

        names = list(table.index)
        forbidden = [(names[0], names[1]), (names[1], names[2]), (names[0], names[2])]
        same_group = {}
        for mode in (MIX, KEEP):
            teams = make_teams(first, 7, mode, forbidden, seed=1)
            report = team_report(first, teams, 7, forbidden)
            assert teams == make_teams(first, 7, mode, forbidden, seed=1)
            assert sorted(teams) == sorted(names) and not report["issues"], report["issues"]
            same_group[mode] = report["teams"]["같은 그룹 쌍(%)"].mean()
            digest.update(repr(sorted(teams.items())).encode())
        assert same_group[MIX] < same_group[KEEP]

        started = time.perf_counter()
        same = experiment_choice_limit(datas[0], ALL_QUESTIONS, max_choices(datas[0]))
        assert (same["순위 최소"] == same["순위 최대"]).all()  # k가 최대면 원자료와 같아야 한다
        for frame in (experiment_choice_limit(datas[0], ALL_QUESTIONS, 1), experiment_nonresponse(datas[0], ALL_QUESTIONS, 5),
                      experiment_group_stability(first)):
            assert len(frame) == 28
            digest.update(frame.to_csv().encode())
        assert time.perf_counter() - started < 10
        digest.update(table.to_csv().encode())
        assert curriculum(m)

        extra = ""
        if len(datas) == 2:
            diff = compare(*results)
            assert len(diff["kept"]) + len(diff["lost"]) == first["G"].number_of_edges()
            changes = diff["students"].set_index("학생")["상태 변화"]
            assert set(changes.index[changes == "해소"]) == set(table.index[table["상태"] == NEED])
            assert results[1]["metrics"]["cross"] > m["cross"]
            extra = (f" → 2차 그룹 간 {results[1]['metrics']['cross']:.2f}, 확인 필요 {results[1]['metrics']['need']}명, "
                     f"같은 그룹 쌍 유지 {diff['pair_ratio']:.2f}")
        if len(datas[0]["questions"]) == 2:
            _, changed = experiment_questions({q: analyze(datas[0], q) for q in datas[0]["questions"]})
            assert len(changed)
        print(f"{preset}: 상호 {m['reciprocity']:.2f}, 그룹 {m['n_groups']}개, 그룹 간 {m['cross']:.2f}, "
              f"집중도 {m['concentration']:.2f}, 확인 필요 {m['need']}명, 분석 {analyzed:.2f}초{extra}")

    # 같은 값이면 쌍의 3월 표와 단일 학급이 같다
    assert generate_pair()[0].equals(generate_class()[0])
    # 응답률이 낮아도 미응답을 '관계 확인 필요'로 세지 않는다
    df, roster = generate_class(response_rate=0.7, n=30, need=3)
    table = analyze(load(df, roster))["table"]
    assert (table["상태"] == NEED).sum() == 3 and table["상태"].str.startswith(MISSING).sum() == 9
    # 극단적인 설정에서도 만들어진다
    for p in (dict(n=15, groups=6, need=5, k=5, p_in=1.0, skew=1.0), dict(n=35, groups=2, k=1, response_rate=0.7, skew=1.0)):
        generate_pair(**p)
        analyze(load(*generate_class(**p)))

    # 형식 ② 숫자만 다른 열, 재제출, 자기·중복 선택, 유사 이름
    wide = pd.DataFrame({"타임스탬프": ["2026. 3. 2 오전 9:01:02"] * 4, "번호": list("1234"),
                         "이름": ["김 민준", "이서연", "박도윤", "박도윤"],
                         "같이 놀고 싶은 친구1": ["이서연", "김민쥰", "", "이서연"],
                         "같이 놀고 싶은 친구2": ["김민준", "박도윤", "", "이서연"]})
    spec = detect_columns(wide)
    assert spec["name"] == "이름" and spec["ignore"] == ["타임스탬프", "번호"], spec
    assert spec["questions"] == {"같이 놀고 싶은 친구": ["같이 놀고 싶은 친구1", "같이 놀고 싶은 친구2"]}, spec
    (match,) = suggest_matches(wide, spec)
    assert match == {"원래 표기": "김민쥰", "제안 이름": "김민준", "적용": False}
    q = build_data(wide, spec, mapping={"김민쥰": "김민준"})["quality"]
    assert (q["self_picks"], q["duplicates"], q["resubmitted"], q["unmatched"]) == (1, 1, 1, []), q
    assert build_data(wide, spec)["quality"]["missing"] == ["김민쥰"]
    assert build_data(wide, spec, roster=["김민준", "이서연", "박도윤"])["quality"]["unmatched"] == ["김민쥰"]
    # 형식 ③ edge list
    edges = read_csv_bytes("from,to,weight\n가,나,2\n나,가,1\n가,다,\n가,라,0\n".encode("cp949"))
    result = analyze(build_data(edges, detect_columns(edges)))
    assert result["G"]["가"]["나"]["weight"] == 2 and result["table"].at["가", "상호 선택"] == 1
    assert "라" not in result["table"].index
    # 선택이 하나도 없어도 멈추지 않는다
    empty = build_data(wide.assign(**{"같이 놀고 싶은 친구1": "", "같이 놀고 싶은 친구2": ""}), spec)
    assert analyze(empty)["metrics"]["reciprocity"] == 0
    # 지킬 수 없는 금지 쌍은 결과에 남는다
    trio = analyze(build_data(wide, spec, mapping={"김민쥰": "김민준"}))
    pairs = list(combinations(trio["table"].index, 2))
    assert any("함께 두지 않을 쌍" in i for i in team_report(trio, make_teams(trio, 2, MIX, pairs), 2, pairs)["issues"])
    assert sheet_csv_url("https://docs.google.com/spreadsheets/d/1OOpDNUMp3GIooYb0PgvTUHpMJqfHxY7f/edit?usp=sharing#gid=77"
                         ).endswith("/export?format=csv&gid=77")
    print("자체 점검 통과", digest.hexdigest()[:16])


if __name__ == "__main__":
    _self_check()
