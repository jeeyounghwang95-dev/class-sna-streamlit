"""학급 관계 네트워크 분석 도구 (Streamlit 화면).

실행: streamlit run app.py
학생 데이터는 st.session_state에만 둔다. st.cache_data·st.cache_resource·파일·로그에는 남기지 않는다.
"""
import json
import re
import sys
import urllib.request
import uuid

import pandas as pd
import streamlit as st
from pyvis.network import Network

import sna

st.set_page_config(page_title="학급 관계 네트워크 분석", layout="wide")
S = st.session_state
IN_BROWSER = sys.platform == "emscripten"  # index.html(stlite)로 열면 서버가 아니라 이 브라우저에서 실행된다

FORM_URL = "https://docs.google.com/forms/d/1OOpDNUMp3GIooYb0PgvTUHpMJqfHxY7fMGNRAM_Xez8/copy"
EXCLUDE = "(분석에서 제외)"
UPLOAD, SHEET, VIRTUAL = "CSV 업로드", "구글 시트 링크", "가상 데이터 생성기"
SCREENS = ["학급 요약", "학생별 분석", "지표 비교", "관계 확인 필요", "모둠 편성", "시점 비교", "한계·편향 실험", "학급교육과정 연결"]
BLUE, ORANGE, GREEN, RED, GRAY = "#257de0", "#f47230", "#00a884", "#d93a3a", "#9aa0a6"
GROUP_COLORS = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
HELP = {
    "받은 선택": "나를 선택한 서로 다른 학생 수",
    "한 선택": "내가 선택한 서로 다른 학생 수. 미응답 학생은 0으로 표시됩니다.",
    "상호 선택": "서로 선택한 상대 수",
    "매개 중심성": "다른 학생들을 잇는 최단 경로에 놓인 정도(0~1). 값이 크면 여러 관계 사이에 놓여 있다는 뜻입니다.",
    "그룹": "선택이 촘촘하게 이어진 묶음의 번호(큰 그룹부터 1). 번호의 크기는 순위가 아닙니다.",
    "상태": "관계 확인 필요: 응답했지만 받은 선택이 0. 미응답: 응답 행이 없음.",
}


# ── 세션과 표시 도우미 ────────────────────────────────────────────────────
def reset(**keep):
    """session_state를 비운다. 위젯 key에 붙는 nonce도 바뀌어 브라우저에 남은 입력값이 되살아나지 않는다."""
    try:  # 업로드한 원본 파일은 session_state 밖에 있으므로 따로 지운다(Streamlit 내부 API)
        from streamlit.runtime.scriptrunner import get_script_run_ctx
        ctx = get_script_run_ctx()
        ctx.uploaded_file_mgr.remove_session_files(ctx.session_id)
    except Exception:
        pass  # 내부 API가 바뀌었다면 파일은 세션이 끝날 때 지워진다
    S.clear()
    S.update(nonce=uuid.uuid4().hex[:8], **keep)


def K(name: str) -> str:
    """일반 위젯 key."""
    return f"{name}-{S.nonce}"


def W(name: str, default=None) -> str:
    """화면을 옮겨도 값이 남는 위젯 key. 기본값은 위젯 인자가 아니라 여기에 준다."""
    key = f"keep-{name}-{S.nonce}"
    if default is not None:
        S.setdefault(key, default)
    return key


def keep_keys() -> list[str]:
    return [key for key in S if str(key).startswith("keep-")]


def hold(keys) -> list[str]:
    """아직 그리지 않은 위젯의 값을 다시 대입해 붙잡고, 붙잡은 key를 돌려준다.

    Streamlit은 한 번이라도 그리지 않은 위젯의 값을 버리므로 실행 끝에 붙잡는다. 다시 나타날 때는 값을 새로
    대입해야 브라우저에도 전달되므로 다음 실행의 처음에 한 번 더 부른다. 안 그러면 빈 메모가 값을 덮어쓴다."""
    held = []
    for key in keys:
        try:
            S[key] = S[key]
            held.append(key)
        except (KeyError, st.errors.StreamlitAPIException):
            pass  # 없는 key이거나, 이번에 그려서 Streamlit이 보관하는 위젯
    return held


def L(name: str) -> str:
    """학생 이름을 화면·다운로드에 쓰는 표기로 바꾼다. 이름은 반드시 이 함수를 거쳐 내보낸다."""
    return S.codes.get(name, "?") if S.anon else name


def shown(df: pd.DataFrame, by: str | None = None, ascending=False) -> pd.DataFrame:
    """'학생' 열을 표시용으로 바꾼다. 명단 순서로 학생을 짐작하지 못하게 먼저 표기 순으로 정렬한다."""
    if "학생" not in df.columns:
        df = df.reset_index()
    if df.empty:
        return df
    df = df.assign(학생=df["학생"].map(L)).sort_values("학생")
    return (df.sort_values(by, ascending=ascending, kind="stable") if by else df).reset_index(drop=True)


def names_text(names) -> str:
    return ", ".join(sorted(map(L, names))) or "없음"


def md(text: str) -> str:
    """CSV에서 온 글자가 마크다운(이미지·링크)으로 해석되지 않게 한다."""
    return re.sub(r"([\\`*_\[\]()#<>!$:~|])", r"\\\1", str(text))


def table(df: pd.DataFrame, **kw):
    st.dataframe(df, hide_index=True, **kw)


def csv_button(label: str, df: pd.DataFrame, filename: str, key: str):
    st.download_button(label, sna.to_csv_bytes(df), filename, "text/csv", key=K(key))


def result(slot: int = 1, question: str | None = None) -> dict:
    """분석 결과. 데이터와 질문마다 한 번만 계산하고 모든 화면이 같은 결과를 쓴다."""
    key = slot, question or current_question()
    if key not in S.results:
        S.results[key] = sna.analyze(S.data[slot], key[1])
    return S.results[key]


def question_options() -> list[str]:
    questions = S.data[1]["questions"]
    return [sna.ALL_QUESTIONS, *questions] if len(questions) > 1 else questions


def current_question() -> str:
    options = question_options()
    return S.get(W("question")) if S.get(W("question")) in options else options[0]


def editor(name: str, df: pd.DataFrame, **kw) -> pd.DataFrame:
    """화면을 옮기거나 익명 모드를 바꿔도 편집 내용이 남는 data_editor. df의 '학생' 열은 실제 이름으로 주고받는다."""
    box = S.editors.get(name)
    if box is None or not box["source"].equals(df):
        box = S.editors[name] = {"source": df, "now": df}
    if "base" not in box or S.refresh_editors:
        base = box["now"]
        if "학생" in base.columns:
            base = base.sort_values("학생", key=lambda col: col.map(L))
        box.update(base=base.reset_index(drop=True), version=uuid.uuid4().hex[:8])
    base = box["base"]
    visible = base.assign(학생=base["학생"].map(L)) if "학생" in base.columns else base
    edited = st.data_editor(visible, key=K(f"editor-{name}-{box['version']}"), hide_index=True, **kw)
    box["now"] = edited.assign(학생=base["학생"]) if "학생" in base.columns else edited
    return box["now"]


# ── 네트워크 그림 ─────────────────────────────────────────────────────────
def draw_network(nodes: list[dict], edges: list[dict]):
    net = Network(height="580px", width="100%", directed=True, cdn_resources="in_line", bgcolor="#ffffff")
    for node in nodes:
        net.add_node(node.pop("id"), **node)
    for edge in edges:
        net.add_edge(edge.pop("a"), edge.pop("b"), **edge)
    net.set_options(json.dumps({
        "layout": {"randomSeed": 42},
        "nodes": {"shape": "dot", "font": {"size": 18, "color": "#202124", "strokeWidth": 4, "strokeColor": "#ffffff"}},
        "edges": {"smooth": {"type": "continuous"}, "arrowStrikethrough": False},
        "physics": {"solver": "forceAtlas2Based", "stabilization": {"iterations": 300},
                    "forceAtlas2Based": {"gravitationalConstant": -70, "centralGravity": 0.02, "springLength": 90}},
        "interaction": {"hover": True},
    }))
    html = net.generate_html()
    # pyvis는 in_line이어도 부트스트랩을 CDN에서 부른다. 오프라인에서 멈추지 않도록 외부 태그를 없앤다.
    html = re.sub(r"<link[^>]*https?://[^>]*>|<script[^>]*src=\"https?://[^>]*>\s*</script>", "", html)
    html = html.replace("</head>", "<style>body{margin:0}center{display:none}#mynetwork{box-sizing:border-box}</style></head>", 1)
    html = html.replace(
        "network = new vis.Network(container, data, options);",
        "network = new vis.Network(container, data, options);\n"
        'network.once("stabilizationIterationsDone", () => network.fit());')
    if hasattr(st, "iframe"):  # 최신 Streamlit은 components.html을 없앨 예정이라고 알린다
        st.iframe(html, height=600)
    else:
        import streamlit.components.v1 as components
        components.html(html, height=600)


def legend(*items: tuple[str, str]):
    st.markdown(" &nbsp; ".join(
        f"<span style='color:{color};font-weight:700'>{mark}</span> {text}" for (mark, color), text in items),
        unsafe_allow_html=True)


def class_network(res: dict, group_colors: bool, mark_status: bool, numbers: bool):
    G, df = res["G"], res["table"]
    nodes, edges = [], []
    for s in sorted(G, key=L):
        row = df.loc[s]
        border, fill, dashes = "#5f6368", "#c9d7ea", False
        label, title = L(s), L(s)
        if group_colors:
            number = int(row["그룹"])
            fill = GROUP_COLORS[number - 1] if number <= len(GROUP_COLORS) else GRAY
            label += f" ({number})"
        if mark_status and row["상태"] != sna.NORMAL:
            need = row["상태"] == sna.NEED
            border, dashes = (RED, False) if need else ("#202124", [5, 5])
            title += f"\n{row['상태']}"
        if numbers:
            title += f"\n받은 선택 {row['받은 선택']}명, 한 선택 {row['한 선택']}명, 상호 선택 {row['상호 선택']}명"
        marked = border != "#5f6368"
        nodes.append({"id": L(s), "label": label, "title": title, "size": 10 + 4 * int(row["받은 선택"]),
                      "color": {"background": fill, "border": border, "highlight": {"background": fill, "border": border}},
                      "borderWidth": 4 if marked else 1, "shapeProperties": {"borderDashes": dashes}})
    for a, b in sorted(G.edges, key=lambda e: (L(e[0]), L(e[1]))):
        mutual = G.has_edge(b, a)
        if mutual and L(a) > L(b):
            continue  # 서로 선택한 쌍은 양쪽 화살표가 있는 굵은 선 하나로 그린다
        edges.append({"a": L(a), "b": L(b), "width": 4 if mutual else 1, "color": "#5f6368" if mutual else "#b4b9bf",
                      "arrows": "to, from" if mutual else "to"})
    draw_network(nodes, edges)


def ego_network(res: dict, student: str):
    G = res["G"]
    sent, received = set(G.successors(student)), set(G.predecessors(student))
    nodes = [{"id": L(student), "label": L(student), "title": L(student), "size": 26, "color": "#5f6368"}]
    edges = []
    for other in sorted(sent | received, key=L):
        nodes.append({"id": L(other), "label": L(other), "title": L(other), "size": 16, "color": "#c9d7ea"})
        kind = (GREEN, 4, "to, from") if other in sent & received else (ORANGE, 2, "to") if other in sent else (BLUE, 2, "from")
        edges.append({"a": L(student), "b": L(other), "color": kind[0], "width": kind[1], "arrows": kind[2]})
    legend((("←", BLUE), "받은 선택"), (("→", ORANGE), "한 선택"), (("↔", GREEN), "상호 선택(굵은 선)"))
    draw_network(nodes, edges)


# ── 사이드바 ──────────────────────────────────────────────────────────────
def sidebar():
    with st.sidebar:
        st.header("학급 관계 네트워크")
        if st.button("새 분석 시작", key=K("restart"), help="입력한 데이터와 결과를 지우고 데이터 준비 화면으로 돌아갑니다."):
            reset(anon_default=S.anon, practice_default=S.practice)
            st.rerun()
        before = S.get("anon")
        S.anon = st.toggle("익명 모드", key=W("anon", S.get("anon_default", True)),
                           help="이름을 S01, S02…로 바꿔 화면과 다운로드에 표시합니다. 코드 순서는 가나다순과 무관합니다.")
        S.practice = st.toggle("해석 연습 모드", key=W("practice", S.get("practice_default", False)),
                               help="학급 요약과 학생별 분석에서 그래프만 먼저 보여 줍니다. 해석을 적은 뒤 지표를 공개합니다.")
        S.refresh_editors = before != S.anon
        if S.refresh_editors:
            hold(keep_keys())  # 이름 표기가 바뀌면 선택 상자가 새로 만들어지므로 고른 학생을 다시 넣는다
        if S.get("data"):
            st.selectbox("분석 질문", question_options(), key=W("question"),
                         help="'전체 합산'은 질문을 모두 더한 관계입니다." if len(question_options()) > 1 else None)
        st.warning("분석 결과를 학생·학부모에게 그대로 공개하지 마세요")
        if st.button("데이터 삭제", key=K("wipe"), type="primary", help="이 세션에 보관된 데이터, 결과, 메모를 모두 지웁니다."):
            reset(wiped=True)
            st.rerun()


# ── A. 데이터 준비 ────────────────────────────────────────────────────────
def start_analysis(datas: dict[int, dict]):
    S.data, S.results, S.experiments, S.editors, S.revealed = datas, {}, {}, {}, set()
    S.codes = sna.make_codes(*(d["roster"] for d in datas.values()))
    S.pop("teams", None)


def use_virtual(slot: int, df: pd.DataFrame, roster: list[str]):
    S.raw[slot] = {"kind": VIRTUAL, "df": df, "roster": roster}


def load_preset(name: str):
    frames, roster = sna.make_preset(name)
    S.raw = {}
    for slot, df in enumerate(frames, 1):
        use_virtual(slot, df, roster)
    start_analysis({slot: sna.build_data(raw["df"], sna.detect_columns(raw["df"], roster), roster)
                    for slot, raw in S.raw.items()})


def input_upload(slot: int):
    file = st.file_uploader("CSV 파일", type="csv", key=K(f"file{slot}"),
                            help="구글 설문 응답 시트를 CSV로 내려받은 파일이나 from, to, weight 열이 있는 파일")
    if file:
        try:
            S.raw[slot] = {"kind": UPLOAD, "df": sna.read_csv_bytes(file.getvalue()), "roster": None}
        except Exception as error:
            S.raw.pop(slot, None)
            st.error(f"파일을 읽지 못했습니다. 쉼표로 구분된 CSV인지 확인해 주세요. ({type(error).__name__}: {error})")
    elif S.raw.get(slot, {}).get("kind") == UPLOAD:
        S.raw.pop(slot)


def input_sheet(slot: int):
    link = st.text_input("구글 시트 공유 링크", key=W(f"link{slot}"), placeholder="https://docs.google.com/spreadsheets/d/…")
    if st.button("시트 불러오기", key=K(f"load{slot}"), disabled=not link):
        S.raw.pop(slot, None)
        try:
            with st.spinner("시트를 불러오는 중입니다."), urllib.request.urlopen(sna.sheet_csv_url(link), timeout=15) as response:
                S.raw[slot] = {"kind": SHEET, "df": sna.read_csv_bytes(response.read()), "roster": None}
        except (ValueError, OSError) as error:
            reason = f"{error}" if isinstance(error, ValueError) else type(error).__name__
            st.error("시트를 불러오지 못했습니다. 구글 시트의 공유 설정을 '링크가 있는 모든 사용자 보기'로 바꾼 뒤 "
                     f"다시 시도해 주세요. ({reason})")


def input_virtual(slot: int):
    if slot == 2:
        params = S.get("virtual_params")
        if not params or S.raw.get(1, {}).get("kind") != VIRTUAL:
            st.info("2차 가상 데이터는 1차와 같은 학급이어야 합니다. 1차 데이터를 '가상 데이터 생성기'의 세부 설정으로 먼저 만들어 주세요.")
        elif st.button("1차 학급의 7월 데이터 생성", key=K("july")):
            _, july, roster = sna.generate_pair(**params)
            use_virtual(2, july, roster)
        return
    st.caption("버튼을 누르면 가상 학급을 만들어 바로 분석합니다. 실제 학생과 무관한 이름입니다.")
    notes = {"기본 학급": "28명, 그룹 4개, 질문 2개", "그룹이 분절된 학급": "그룹 안 선택 확률 0.95",
             "3월/7월 쌍": "두 시점 비교 화면까지 사용"}
    for column, name in zip(st.columns(3), sna.PRESETS):
        if column.button(name, key=K(f"preset-{name}"), type="primary"):
            load_preset(name)
            st.rerun()
        column.caption(notes[name])
    with st.expander("세부 설정으로 생성"):
        d, (a, b, c) = sna.DEFAULTS, st.columns(3)
        params = dict(
            n=a.slider("학생 수", 15, 35, key=W("g-n", d["n"])),
            groups=a.slider("그룹 수", 2, 6, key=W("g-groups", d["groups"])),
            need=a.slider("관계 확인 필요 학생 수", 0, 5, key=W("g-need", d["need"]),
                          help="총 선택 수가 적으면(선택 인원 1명, 낮은 응답률) 설정보다 많아질 수 있습니다."),
            k=b.slider("선택 인원", 1, 5, key=W("g-k", d["k"])),
            p_in=b.slider("그룹 내 선택 확률", 0.0, 1.0, step=0.05, key=W("g-pin", d["p_in"])),
            skew=b.slider("선택 쏠림 정도", 0.0, 1.0, step=0.1, key=W("g-skew", d["skew"]), help="클수록 몇몇 학생에게 선택이 모입니다."),
            response_rate=c.slider("응답률", 0.7, 1.0, step=0.05, key=W("g-rate", d["response_rate"])),
            n_questions=c.slider("질문 수", 1, 2, key=W("g-q", d["n_questions"]), help="질문 2는 그룹 밖 선택이 더 많게 만들어집니다."),
            seed=c.number_input("seed", 0, 99999, key=W("g-seed", d["seed"]), help="같은 seed면 같은 학급이 만들어집니다."),
        )
        if st.button("이 설정으로 생성", key=K("generate")):
            df, roster = sna.generate_class(**params)
            S.raw.pop(2, None)
            S.virtual_params = params
            use_virtual(1, df, roster)


def input_section(slot: int):
    method = st.segmented_control("입력 방식", [UPLOAD, SHEET, VIRTUAL], key=W(f"method{slot}", VIRTUAL if slot == 1 else UPLOAD))
    if method and S.raw.get(slot, {}).get("kind", method) != method:
        S.raw.pop(slot)  # 다른 방식으로 바꾸면 앞서 넣은 데이터는 버린다
    {UPLOAD: input_upload, SHEET: input_sheet, VIRTUAL: input_virtual}.get(method, lambda _: st.info("입력 방식을 골라 주세요."))(slot)


def edit_columns(slot: int, df: pd.DataFrame, roster: list[str] | None) -> dict | None:
    """자동 인식 결과를 보여 주고 고친 결과를 돌려준다."""
    auto = sna.detect_columns(df, roster)
    cols = list(df.columns)
    tag = f"{slot}-{abs(hash((tuple(cols), len(df), str(auto))))}"  # 데이터가 바뀌면 위젯도 새로 만든다
    st.markdown("**열 인식 확인**")
    table(pd.DataFrame([{"열": c, "인식 결과": "이름" if c == auto["name"] else "가중치" if c == auto["weight"] else
                         next((f"관계 → {q}" for q, members in auto["questions"].items() if c in members), "무시")} for c in cols]))
    with st.expander("인식 결과 수정", expanded=not (auto["name"] and auto["questions"])):
        if auto["format"] == "edges":
            st.caption("선택한 학생(from) → 선택받은 학생(to) 형식으로 읽었습니다.")
            a, b, c = st.columns(3)
            name = a.selectbox("선택한 학생 열", cols, key=W(f"name{tag}", auto["name"]))
            to = b.selectbox("선택받은 학생 열", cols, key=W(f"to{tag}", auto["questions"][sna.EDGE_QUESTION][0]))
            weights = ["(없음)", *cols]
            weight = c.selectbox("가중치 열", weights, key=W(f"weight{tag}", auto["weight"] or "(없음)"))
            if name == to:
                st.error("선택한 학생 열과 선택받은 학생 열이 같습니다.")
                return None
            return {**auto, "name": name, "weight": None if weight == "(없음)" else weight, "questions": {sna.EDGE_QUESTION: [to]}}
        name = st.selectbox("이름 열", cols, 0 if auto["name"] else None, key=W(f"name{tag}", auto["name"]))
        ignore = st.multiselect("무시할 열", cols, key=W(f"ignore{tag}", auto["ignore"]),
                                help="여기에 넣은 열은 질문에 넣어도 쓰지 않습니다.")
        free = [c for c in cols if c != name and c not in ignore]
        detected = list(auto["questions"].values())
        count = st.selectbox("질문 수", list(range(1, max(5, len(detected)) + 1)), key=W(f"count{tag}", max(len(detected), 1)))
        questions, used = {}, set()
        for i in range(count):
            picked = st.multiselect(f"질문 {i + 1}의 관계 열", cols, key=W(f"q{tag}-{i}", detected[i] if i < len(detected) else []),
                                    help="'친구1, 친구2'처럼 한 질문에 딸린 열은 함께 넣습니다.")
            picked = [c for c in picked if c in free and c not in used]
            if picked:
                used.update(picked)
                questions[sna.question_label(picked, questions)] = picked
        left = [c for c in free if c not in used]
        if left:
            st.caption(f"질문에 넣지 않은 열은 쓰지 않습니다: {md(', '.join(left))}")
    if not name or not questions:
        st.error("이름 열과 관계 열을 찾지 못했습니다. '인식 결과 수정'에서 직접 골라 주세요.")
        return None
    return {**auto, "name": name, "ignore": ignore, "questions": questions}


def match_names(slot: int, df: pd.DataFrame, spec: dict, roster: list[str] | None) -> dict[str, str | None]:
    st.markdown("**이름 매칭**")
    rows = sna.suggest_matches(df, spec, roster)
    if not rows:
        st.success("모든 이름이 정확히 일치해 자동 적용했습니다.")
        return {}
    unmatched = f"명단과 일치하지 않는 이름이 {len(rows)}개 있습니다. 정확히 일치한 이름은 자동 적용했습니다."
    saved = S.mappings.setdefault(slot, {})
    if S.anon:
        st.info(f"{unmatched} 익명 모드에서는 원래 이름을 표시하지 않습니다. 확인하려면 사이드바에서 익명 모드를 끄세요.")
        return {raw: target for raw, target in saved.items() if raw in {r["원래 표기"] for r in rows}}
    st.caption(f"{unmatched} 제안 이름이 맞으면 '적용'을 체크하세요. 이름 칸을 눌러 직접 고르거나 '{EXCLUDE}'를 고를 수도 있습니다.")
    known = sorted(set(roster or [sna.norm(v) for v in df[spec["name"]] if sna.norm(v)]))
    edited = editor(f"match{slot}", pd.DataFrame(rows), disabled=["원래 표기"], column_config={
        "제안 이름": st.column_config.SelectboxColumn(options=[EXCLUDE, *known]),
        "적용": st.column_config.CheckboxColumn(help="체크한 행만 적용됩니다.")})
    saved.clear()
    for raw, target, apply in edited[["원래 표기", "제안 이름", "적용"]].itertuples(index=False):
        if apply and isinstance(target, str) and target:
            saved[raw] = None if target == EXCLUDE else target
    return dict(saved)


def show_quality(data: dict):
    q, n, answered = data["quality"], len(data["roster"]), len(data["respondents"])
    st.markdown("**데이터 품질 요약**")
    for column, (label, value) in zip(st.columns(4), [
            ("명단 수", f"{n}명"), ("응답자 수", f"{answered}명"), ("응답률", f"{answered / n:.0%}"), ("매칭 실패 이름", f"{len(q['unmatched'])}개")]):
        column.metric(label, value)
    st.write(f"미응답 학생 {len(q['missing'])}명: {md(names_text(q['missing']))}")
    if q["unmatched"]:
        st.caption("매칭 실패 이름은 명단에 없어 분석에서 뺐습니다." if q["explicit_roster"] else
                   "학급 명단이 없어, 응답자 중에 없는 이름도 학급 학생(미응답)으로 넣었습니다. 명단을 입력하면 더 정확합니다.")
    table(pd.DataFrame(q["per_question"]), column_config={
        "최소": st.column_config.NumberColumn(help="1인당 선택 수의 최솟값"), "중앙값": st.column_config.NumberColumn(help="1인당 선택 수의 중앙값"),
        "최대": st.column_config.NumberColumn(help="1인당 선택 수의 최댓값"), "빈 응답": st.column_config.NumberColumn(help="이 질문에 아무도 고르지 않은 응답자 수")})
    notes = [f"자기 선택 {q['self_picks']}건과 중복 선택 {q['duplicates']}건을 제거했습니다."]
    if q["resubmitted"]:
        notes.append(f"같은 이름의 응답이 겹친 {q['resubmitted']}건은 마지막 응답만 썼습니다. 동명이인이라면 이름 뒤에 A, B를 붙여 구분해 주세요.")
    if q["blank_names"]:
        notes.append(f"이름이 빈 행 {q['blank_names']}개를 뺐습니다.")
    if q["dropped_weights"]:
        notes.append(f"가중치가 0 이하인 행 {q['dropped_weights']}개를 뺐습니다.")
    st.caption(" ".join(notes))


def check_section(slot: int):
    """열 인식 → 이름 매칭 → 명단 → 품질 요약. 분석할 수 있으면 S.checked에 담는다."""
    raw = S.raw[slot]
    df = raw["df"]
    st.subheader(f"{slot}차 데이터 확인")
    roster = sna.split_names(S.get(W(f"roster{slot}"), "")) or raw["roster"]
    spec = edit_columns(slot, df, roster)
    mapping = match_names(slot, df, spec, roster) if spec else {}
    st.text_area("학급 명단 (선택)", key=W(f"roster{slot}"), placeholder="이름을 쉼표나 줄바꿈으로 구분해 입력",
                 help="입력하면 이 명단을 기준으로 이름을 맞추고 미응답을 판정합니다. 가상 데이터는 만들 때의 명단을 자동으로 씁니다.")
    if not spec:
        return
    data = sna.build_data(df, spec, roster, mapping)
    if len(data["roster"]) < 2 or not data["respondents"]:
        st.error("분석할 학생이 부족합니다. 열 인식 결과와 명단을 확인해 주세요.")
        return
    S.codes = sna.make_codes(*(d["roster"] for d in [*S.checked.values(), data]))
    S.checked[slot] = data
    show_quality(data)
    if raw["kind"] == VIRTUAL:
        virtual_download(slot, spec)


def virtual_download(slot: int, spec: dict | None = None):
    df = S.raw[slot]["df"]
    spec = spec or sna.detect_columns(df, S.raw[slot]["roster"])
    csv_button(f"{slot}차 가상 데이터 CSV 다운로드", sna.recode_frame(df, spec, L), f"가상데이터_{slot}차.csv", f"raw{slot}")


def prepare_page():
    st.title("데이터 준비")
    if S.pop("wiped", False):
        st.success("세션에 보관된 데이터를 모두 삭제했습니다.")
    with st.expander("사용 방법"):
        st.markdown(
            "1. 아래에서 입력 방식을 고릅니다. 처음이라면 **가상 데이터 생성기**의 버튼 하나로 바로 결과를 볼 수 있습니다.\n"
            "2. 실제 데이터는 열 인식, 이름 매칭, 품질 요약을 확인한 뒤 **분석 시작**을 누릅니다.\n"
            "3. 결과 화면 위쪽 버튼으로 8개 화면을 오갑니다. 질문, 익명 모드, 해석 연습 모드는 왼쪽 사이드바에서 바꿉니다.\n"
            "4. 2차 시점 데이터를 함께 넣으면 '시점 비교' 화면을 쓸 수 있습니다.\n"
            "5. 끝나면 사이드바의 **데이터 삭제**를 누릅니다. 데이터와 메모는 이 세션에만 있고, 새로 고침해도 사라집니다.")
    with st.expander("설문 안내"):
        st.link_button("구글 설문지 템플릿 복사", FORM_URL)
        st.markdown(
            "**문항 예시**\n"
            "- 모둠 활동을 함께 하고 싶은 친구를 3명까지 골라 주세요.\n"
            "- 쉬는 시간을 함께 보내고 싶은 친구를 3명까지 골라 주세요.\n\n"
            "**주의**\n"
            "- 선택 인원 제한과 문항 표현에 따라 결과가 달라집니다. 두 시점을 비교하려면 문항과 인원을 똑같이 유지하세요.\n"
            "- 함께하고 싶지 않은 친구를 묻는 문항은 쓰지 않기를 권합니다.")
    if IN_BROWSER:
        st.info("이 페이지는 올린 파일을 서버로 보내지 않고 이 기기의 브라우저 안에서만 분석합니다. "
                "실제 학생 데이터는 공용 컴퓨터에서 쓰지 말고, 내려받은 파일은 안전하게 보관하세요")
    else:
        st.warning("공개 서버에 실제 학생 데이터를 올리지 마세요. 강의 실습은 가상 데이터를 사용하세요")

    st.subheader("1차 데이터 입력")
    input_section(1)
    second = st.toggle("2차 시점 데이터 추가 (선택)", key=W("second"))
    if second:
        st.subheader("2차 데이터 입력")
        input_section(2)
    S.checked = {}
    slots = [slot for slot in (1, 2) if slot in S.raw and (slot == 1 or second)]
    for slot in slots:
        st.divider()
        check_section(slot)
    if 1 in slots:
        st.divider()
        ready = all(slot in S.checked for slot in slots)
        if st.button("분석 시작", key=K("start"), type="primary", disabled=not ready):
            start_analysis(S.checked)
            st.rerun()


# ── B-1. 학급 요약 ────────────────────────────────────────────────────────
def practice_gate(tag: str) -> bool:
    """해석 연습 모드에서 수치를 보여도 되면 참. 아직이면 '내 해석' 칸과 공개 버튼만 보인다."""
    key = tag, current_question()
    revealed = key in S.revealed
    if st.button("지표 다시 숨기기" if revealed else "지표 공개", key=K(f"reveal-{tag}"), type="secondary" if revealed else "primary"):
        S.revealed ^= {key}
        st.rerun()
    return revealed


def my_reading(tag: str):
    st.text_area("내 해석", key=W(f"reading-{tag}-{question_options().index(current_question())}"), height=180,
                 placeholder="그래프에서 보이는 것과 더 확인하고 싶은 것을 적어 보세요.")


def summary_metrics(res: dict):
    m = res["metrics"]
    cards = [
        ("학생 수", f"{m['n']}명", None), ("응답률", f"{m['response_rate']:.0%}", "응답한 학생 / 명단 학생"),
        ("상호 선택 비율", f"{m['reciprocity']:.2f}", "전체 선택 가운데 서로 선택한 비율"),
        ("그룹 수", f"{m['n_groups']}개", "2명 이상인 그룹만 셉니다."),
        ("그룹 간 선택 비율", f"{m['cross']:.2f}", "다른 그룹으로 향한 선택 / 전체 선택"),
        ("받은 선택 집중도", f"{m['concentration']:.2f}", "받은 선택 상위 20% 학생이 받은 선택 / 전체 선택"),
        ("관계 확인 필요 학생 수", f"{m['need']}명", HELP["상태"]), ("미응답 학생 수", f"{m['missing']}명", "명단에는 있지만 응답 행이 없는 학생"),
        ("밀도", f"{m['density']:.2f}", "선택 인원이 고정된 설문에서는 밀도가 설문 설계로 거의 결정됨"),
    ]
    for start in (0, 5):
        for column, (label, value, tip) in zip(st.columns(5), cards[start:start + 5]):
            column.metric(label, value, help=tip)


def show_notes(res: dict):
    st.markdown("**규칙 기반 해석**")
    for note in sna.class_notes(res["metrics"]):
        st.markdown(f"- {md(note)}")


def summary_screen():
    res = result()
    open_numbers = True
    if S.practice:
        st.info("해석 연습 모드: 그래프를 보고 해석을 먼저 적은 뒤 '지표 공개'를 누르세요.")
        open_numbers = practice_gate("summary")
        if open_numbers:
            left, right = st.columns(2)
            with left:
                my_reading("summary")
            with right:
                show_notes(res)
        else:
            my_reading("summary")
    if open_numbers:
        summary_metrics(res)
    st.markdown("**전체 네트워크**")
    a, b = st.columns(2)
    colored = a.toggle("그룹 색 보기", key=W("show-groups"))
    marked = b.toggle("관계 확인 필요 표시", key=W("show-need")) if open_numbers else False
    legend((("●", "#8fa9cc"), "원이 클수록 받은 선택이 많음"), (("→", "#80868b"), "선택 방향"), (("↔", "#5f6368"), "상호 선택(굵은 선)"),
           *([(("◯", RED), "관계 확인 필요"), (("◌", "#202124"), "미응답")] if marked else []))
    if colored:
        groups = sorted(set(res["table"]["그룹"]))
        legend(*((("●", GROUP_COLORS[g - 1] if g <= len(GROUP_COLORS) else GRAY), f"그룹 {g}") for g in groups))
        st.caption("이름 옆 괄호는 그룹 번호입니다. 9번째 그룹부터는 회색으로 표시합니다.")
    class_network(res, colored, marked, open_numbers)
    if not open_numbers:
        return
    if not S.practice:
        show_notes(res)
    st.markdown("**그룹별 구성원**")
    table(pd.DataFrame([{"그룹": g, "인원": len(part), "구성원": names_text(part.index)} for g, part in res["table"].groupby("그룹")]),
          column_config={"그룹": st.column_config.NumberColumn(help=HELP["그룹"]), "구성원": st.column_config.TextColumn(width="large")})
    with st.expander("분석에 사용한 데이터"):
        for slot, data in S.data.items():
            st.markdown(f"##### {slot}차 데이터")
            show_quality(data)
            if S.raw.get(slot, {}).get("kind") == VIRTUAL:
                virtual_download(slot)


# ── B-2. 학생별 분석 ──────────────────────────────────────────────────────
def memo_key(student: str) -> str:
    return W(f"memo-{S.codes[student]}")  # key는 브라우저로 전달되므로 이름 대신 코드를 쓴다


def student_screen():
    res = result()
    df, G = res["table"], res["G"]
    students = sorted(df.index, key=L)
    student = st.selectbox("학생", students, format_func=L, key=W("student"))
    row = df.loc[student]
    tag = f"student-{S.codes[student]}"
    open_numbers = not S.practice or (tag, current_question()) in S.revealed
    if S.practice and open_numbers:
        mine, left, right = st.columns([3, 4, 5])  # 공개한 지표와 제안을 내 해석 바로 옆에 놓는다
    else:
        left, right = st.columns([2, 3])
        mine = left
    if S.practice:
        with mine:
            st.info("해석 연습 모드: 그래프를 보고 해석을 먼저 적은 뒤 '지표 공개'를 누르세요.")
            my_reading(tag)
            practice_gate(tag)
    with left:
        if open_numbers:
            if row["상태"] != sna.NORMAL:
                st.markdown(f"**상태: {row['상태']}** · {sna.status_reason(row)}")
            values = [str(row[m]) for m in sna.METRICS[:3]] + [f"{row['매개 중심성']:.3f}", f"그룹 {row['그룹']}"]
            table(pd.DataFrame({"지표": [*sna.METRICS, "소속 그룹"], "값": values}))
            with st.expander("지표 설명"):
                for name in [*sna.METRICS, "그룹"]:
                    st.markdown(f"- **{name}**: {HELP[name]}")
            st.markdown("**규칙 기반 제안**")
            for item in sna.suggestions(res, student, L):
                st.markdown(f"- {md(item['제안'])}  \n  근거: {md(item['근거'])}")
        st.text_area("교사 관찰 메모", key=memo_key(student), help="이 세션에만 보관합니다. 남기려면 아래 피드백 카드를 내려받으세요.")
    with right:
        st.markdown(f"**{md(L(student))}의 관계 네트워크** (직접 이어진 친구까지)")
        ego_network(res, student)
        if not G.in_degree(student) and not G.out_degree(student):
            st.caption("직접 이어진 선택이 0건입니다.")
        if open_numbers:
            with st.expander("상세 관계 목록"):
                st.write(f"나를 선택한 학생 {G.in_degree(student)}명: {md(names_text(G.predecessors(student)))}")
                st.write(f"내가 선택한 학생 {G.out_degree(student)}명: {md(names_text(G.successors(student)))}")
    if open_numbers:
        cards = []
        for s in students:
            found, r = sna.suggestions(res, s, L), df.loc[s]
            numbers = f"받은 선택 {r['받은 선택']}명, 한 선택 {r['한 선택']}명, 상호 선택 {r['상호 선택']}명, 매개 중심성 {r['매개 중심성']:.3f}"
            cards.append({"학생": L(s), "근거 수치": numbers + " / " + " / ".join(f["근거"] for f in found),
                          "제안": " / ".join(f["제안"] for f in found), "교사 메모": S.get(memo_key(s), "")})
        csv_button("피드백 카드 CSV 다운로드 (전체 학생)", pd.DataFrame(cards), "피드백카드.csv", "cards")


# ── B-3. 지표 비교 ────────────────────────────────────────────────────────
def metrics_screen():
    df = shown(result()["table"])
    a, b = st.columns(2)
    metric = a.selectbox("지표", sna.METRICS, key=W("metric"), help="각 지표의 뜻은 아래 표의 열 이름에 마우스를 올리면 볼 수 있습니다.")
    top = b.slider("상위 몇 명까지 볼까요?", 5, 20, key=W("top", 10))
    best = df.sort_values(metric, ascending=False, kind="stable").head(top)
    # st.bar_chart는 막대를 글자 순으로 놓는다. 보이지 않는 글자를 순위만큼 앞에 붙여 내림차순을 지킨다
    chart = best.assign(학생=["\u200b" * i + s for i, s in enumerate(best["학생"])])
    st.bar_chart(chart, x="학생", y=metric, horizontal=True, color=BLUE, height=60 + 30 * len(best))
    st.caption(f"{md(current_question())} 기준 {metric} 상위 {len(best)}명입니다. 값의 크기만으로 학생을 평가하지 마세요. {sna.CHECK}")
    st.markdown("**전체 지표**")
    table(df, column_config={**{name: st.column_config.Column(help=HELP[name]) for name in [*sna.METRICS, "그룹", "상태"]},
                             "매개 중심성": st.column_config.NumberColumn(help=HELP["매개 중심성"], format="%.3f")})
    csv_button("지표 표 CSV 다운로드", df, "지표표.csv", "metrics-csv")


# ── B-4. 관계 확인 필요 ───────────────────────────────────────────────────
def need_screen():
    res = result()
    df = res["table"]
    st.warning("이 결과만으로 학생의 사회성을 판단하지 마세요. 자기보고 데이터라서 응답한 날의 상황, 선택 인원 제한, 문항 표현에 따라 달라지고 학급 밖 관계는 담기지 않습니다.")
    target = df[df["상태"] != sna.NORMAL]
    if target.empty:
        st.success(f"학생 {len(df)}명이 모두 응답했고 받은 선택이 1명 이상입니다. {sna.CHECK}")
        return
    view = shown(target.assign(**{"근거 설명": [sna.status_reason(r) for _, r in target.iterrows()]}))
    table(view[["학생", "상태", "받은 선택", "한 선택", "근거 설명"]],
          column_config={"상태": st.column_config.Column(help=HELP["상태"]), "근거 설명": st.column_config.TextColumn(width="large")})
    st.markdown("**학생별 규칙 기반 제안**")
    for s in sorted(target.index, key=L):
        with st.container(border=True):
            st.markdown(f"**{md(L(s))}** · {target.at[s, '상태']}")
            for item in sna.suggestions(res, s, L):
                st.markdown(f"- {md(item['제안'])}  \n  근거: {md(item['근거'])}")


# ── B-5. 모둠 편성 ────────────────────────────────────────────────────────
def teams_screen():
    res = result()
    students = sorted(res["table"].index, key=L)
    n = len(students)
    a, b, c = st.columns(3)
    by = a.radio("기준", ["모둠 수", "모둠 인원"], horizontal=True, key=W("team-by"))
    if by == "모둠 수":
        count = a.number_input("모둠 수", 1, n, key=W("team-count", min(7, n)))
    else:
        count = -(-n // a.number_input("모둠 인원(최대)", 2, n, key=W("team-size", min(4, n))))
        a.caption(f"{n}명을 모둠 {count}개로 나눕니다.")
    mode = b.radio("방식", [sna.MIX, sna.KEEP], key=W("team-mode"), help="관계 그룹은 '학급 요약'의 그룹과 같습니다.")
    seed = c.number_input("seed", 0, 99999, key=W("team-seed", 42), help="같은 설정과 seed면 같은 모둠이 나옵니다. 다른 편성을 보려면 바꿔 보세요.")
    pairs = [(x, y) for i, x in enumerate(students) for y in students[i + 1:]]
    forbidden = st.multiselect("함께 두지 않을 쌍", pairs, format_func=lambda p: f"{L(p[0])} ↔ {L(p[1])}", key=W("team-pairs"),
                               placeholder="이름을 입력해 쌍을 찾으세요")
    if st.button("모둠 편성하기", key=K("team-run"), type="primary"):
        S.teams = {"question": current_question(), "count": int(count), "forbidden": forbidden,
                   "assign": sna.make_teams(res, count, mode, forbidden, int(seed))}
        S.editors.pop("teams", None)
    plan = S.get("teams")
    if not plan:
        st.info("조건을 정하고 '모둠 편성하기'를 누르면 '관계 확인 필요' 학생을 연결된 친구와 같은 모둠에 먼저 배치합니다.")
        return
    if plan["question"] != current_question():
        st.warning(f"이 모둠은 '{md(plan['question'])}' 기준으로 편성했습니다. 아래 통계는 지금 고른 질문으로 다시 계산한 값입니다.")
    stats = st.container()
    st.markdown("**직접 조정**")
    st.caption("모둠 번호를 고치면 위 통계가 바로 다시 계산됩니다.")
    edited = editor("teams", pd.DataFrame({"학생": list(plan["assign"]), "모둠": list(plan["assign"].values())}), disabled=["학생"],
                    column_config={"모둠": st.column_config.SelectboxColumn(options=list(range(1, plan["count"] + 1)), required=True)})
    assign = {s: int(t) for s, t in zip(edited["학생"], edited["모둠"]) if pd.notna(t)}
    report = sna.team_report(res, assign, plan["count"], plan["forbidden"], L)
    with stats:
        st.markdown("**모둠별 구성**")
        table(report["teams"], column_config={
            "구성원": st.column_config.TextColumn(width="large"),
            "모둠 안 선택 수": st.column_config.Column(help="같은 모둠 학생끼리 주고받은 선택의 수"),
            "같은 그룹 쌍(%)": st.column_config.Column(help="모둠 안 두 사람씩 짝지었을 때 기존 관계 그룹이 같은 비율")})
        if len(report["needs"]):
            st.markdown("**'관계 확인 필요' 학생의 모둠 안 연결**")
            table(shown(report["needs"]))
        if report["issues"]:
            st.warning("조건을 지키지 못한 항목\n\n" + "\n".join(f"- {md(i)}" for i in report["issues"]))
        else:
            st.success("지정한 조건을 모두 지켰습니다(지키지 못한 항목 0건).")
    out = shown(edited).sort_values(["모둠", "학생"])
    csv_button("모둠 편성 CSV 다운로드", out[["모둠", "학생"]], "모둠편성.csv", "teams-csv")


# ── B-6. 시점 비교 ────────────────────────────────────────────────────────
def compare_screen():
    st.warning("변화에는 개입 외 요인(시간 경과, 자리 배치, 학급 행사 등)도 섞여 있습니다.")
    if 2 not in S.data:
        st.info("2차 시점 데이터가 없습니다. '새 분석 시작'을 누르고 데이터 준비 화면에서 '2차 시점 데이터 추가'를 켜거나, '3월/7월 쌍' 가상 데이터를 사용하세요.")
        return
    question = current_question()
    if question != sna.ALL_QUESTIONS and question not in S.data[2]["questions"]:
        st.warning(f"2차 데이터에 '{md(question)}' 질문이 없어 두 시점 모두 전체 합산으로 비교합니다.")
        question = sna.ALL_QUESTIONS
    for text in sna.compare_warnings(S.data[1], S.data[2]):
        st.warning(md(text))
    first, second = result(1, question), result(2, question)
    diff = sna.compare(first, second)
    if not diff["common"]:
        st.error("두 시점에 공통으로 있는 이름이 0명이라 비교할 수 없습니다.")
        return

    st.markdown("**학급 지표 변화** (큰 숫자는 2차 값, 화살표는 1차 대비 증감)")
    labels = [("상호 선택 비율", "reciprocity", 2), ("그룹 간 선택 비율", "cross", 2), ("받은 선택 집중도", "concentration", 2),
              ("관계 확인 필요 학생 수", "need", 0), ("미응답 학생 수", "missing", 0), ("그룹 수", "n_groups", 0)]
    for column, (label, key, digits) in zip(st.columns(len(labels)), labels):
        before, after = first["metrics"][key], second["metrics"][key]
        change = f"{after - before:+.{digits}f}"
        column.metric(label, f"{after:.{digits}f}", change if float(change) else None, delta_color="off")
        column.caption(f"1차 {before:.{digits}f}")

    st.markdown("**선택 변화** (두 시점에 모두 있는 학생끼리)")
    for column, (label, key) in zip(st.columns(3), [("새로 생긴 선택", "new"), ("끊긴 선택", "lost"), ("유지된 선택", "kept")]):
        column.metric(label, f"{len(diff[key])}건")
    legend((("→", GRAY), "유지"), (("→", GREEN), "신규"), (("⇢", RED), "끊김(점선)"))
    draw_network(
        [{"id": L(s), "label": L(s), "title": L(s), "size": 16, "color": "#c9d7ea"} for s in sorted(diff["common"], key=L)],
        [{"a": L(a), "b": L(b), "color": color, "width": width, "dashes": dashes, "arrows": "to"}
         for key, color, width, dashes in (("kept", GRAY, 1, False), ("new", GREEN, 2, False), ("lost", RED, 1, [6, 6]))
         for a, b in sorted(diff[key], key=lambda e: (L(e[0]), L(e[1])))])
    for names, text in ((diff["only1"], "1차에만 있는 학생"), (diff["only2"], "2차에만 있는 학생")):
        if names:
            st.write(f"{text} {len(names)}명: {md(names_text(names))}")

    st.markdown("**학생별 변화**")
    students = shown(diff["students"])
    people = [c for c in students.columns if not c.startswith("같은 그룹")]
    table(students[people], column_config={"상태 변화": st.column_config.Column(
        help="'관계 확인 필요' 상태가 해소됐는지, 새로 생겼는지, 유지되는지. 미응답이 끼어 있으면 함께 표시합니다.")})
    st.markdown("**그룹 비교**")
    if diff["pair_ratio"] is not None:
        st.write(f"1차에 같은 그룹이던 {diff['pairs']}쌍 중 {diff['kept_pairs']}쌍({diff['pair_ratio']:.0%})이 2차에도 같은 그룹입니다. {sna.CHECK}")
    st.caption("그룹 번호는 시점마다 새로 매기므로 번호끼리 비교하지 않습니다. 아래는 같은 그룹 친구의 변화입니다.")
    table(students[["학생", "같은 그룹 유지", "같은 그룹 새로", "같은 그룹 떠남"]], column_config={
        "같은 그룹 유지": st.column_config.Column(help="두 시점 모두 같은 그룹인 친구 수"),
        "같은 그룹 새로": st.column_config.Column(help="2차에 새로 같은 그룹이 된 친구 수"),
        "같은 그룹 떠남": st.column_config.Column(help="1차에는 같은 그룹이었지만 2차에는 다른 그룹인 친구 수")})
    csv_button("학생별 변화 CSV 다운로드", students, "시점비교.csv", "compare-csv")


# ── B-7. 한계·편향 실험 ───────────────────────────────────────────────────
def run_table(name: str, df: pd.DataFrame, by: str, ascending=False):
    df = shown(df, by, ascending)
    table(df, column_config={
        "판정 비율(%)": st.column_config.Column(help="반복 중 '관계 확인 필요'로 판정된 비율. 그 학생의 응답이 빠진 반복은 세지 않으며, 원래 미응답이면 비어 있습니다."),
        "현재 순위": st.column_config.Column(help="지금 데이터에서 받은 선택 순위. 값이 같으면 모두 앞 순위로 매기므로, 동점이 늘면 순위 숫자가 작아질 수 있습니다."),
        "순위 최소": st.column_config.Column(help="반복 중 가장 앞선 순위"), "순위 최대": st.column_config.Column(help="반복 중 가장 뒤진 순위"),
        "일치율(%)": st.column_config.Column(help="seed를 바꿔도 같은 친구들과 한 그룹이 되는 정도의 평균"),
        "기준 미만": st.column_config.CheckboxColumn(f"{sna.STABILITY_CUTOFF:.0%} 미만")})
    csv_button("결과 CSV 다운로드", df, f"실험_{name}.csv", f"exp-{name}")


def experiments_screen():
    data, res, question = S.data[1], result(), current_question()
    saved = S.experiments.setdefault(question, {})
    st.caption(f"'{md(question)}' 기준입니다. 같은 관계라도 조사 조건이 바뀌면 결과가 얼마나 흔들리는지 확인합니다.")
    limit, answered = sna.max_choices(data, question), len(data["respondents"])

    with st.container(border=True):
        st.markdown("#### 선택 인원 제한")
        st.write(f"응답자마다 선택한 이름 중 무작위로 k명만 남기는 과정을 {sna.EXPERIMENT_REPS}회 반복합니다.")
        options = list(range(1, max(limit, 1) + 1))
        k = st.selectbox("k (남길 선택 수)", options, key=K(f"limit-k-{limit}"))
        if st.button("선택 인원 제한 실험 실행", key=K("run-limit"), disabled=limit == 0):
            saved["limit"] = k, sna.experiment_choice_limit(data, question, k)
        if "limit" in saved:
            used, df = saved["limit"]
            flips = int(((df["판정 비율(%)"] > 0) & (df["현재 상태"] != sna.NEED)).sum())
            st.write(f"k={used}일 때, 지금은 '관계 확인 필요'가 아닌 학생 중 {flips}명이 한 번 이상 '관계 확인 필요'로 판정됐습니다. {sna.CHECK}")
            run_table("선택인원제한", df, "판정 비율(%)")

    with st.container(border=True):
        st.markdown("#### 응답 누락")
        st.write(f"무작위로 m명의 응답을 빼는 과정을 {sna.EXPERIMENT_REPS}회 반복합니다.")
        options = list(range(1, max(answered - 1, 1) + 1))
        m = st.selectbox("m (뺄 응답자 수)", options, min(4, len(options) - 1), key=K("drop-m"))
        if st.button("응답 누락 실험 실행", key=K("run-drop"), disabled=answered < 2):
            saved["drop"] = m, sna.experiment_nonresponse(data, question, m)
        if "drop" in saved:
            used, df = saved["drop"]
            moved = int((df["순위 최대"] - df["순위 최소"]).max())
            st.write(f"응답자 {used}명이 빠졌을 때, 한 학생의 받은 선택 순위가 최대 {moved}위까지 벌어졌습니다. {sna.CHECK}")
            run_table("응답누락", df, "판정 비율(%)")

    with st.container(border=True):
        st.markdown("#### 그룹 탐지 안정성")
        st.write(f"같은 데이터에 seed만 바꿔 그룹 탐지를 {sna.STABILITY_SEEDS}회 실행하고, 자주 같은 그룹이 된 친구들과 매번 얼마나 겹치는지 봅니다.")
        if st.button("그룹 탐지 안정성 실험 실행", key=K("run-stable")):
            saved["stable"] = sna.experiment_group_stability(res)
        if "stable" in saved:
            df = saved["stable"]
            low = df[df["기준 미만"]]["학생"]
            st.write(f"일치율이 {sna.STABILITY_CUTOFF:.0%} 미만인 학생 {len(low)}명: {md(names_text(low))}. {sna.CHECK}")
            run_table("그룹안정성", df, "일치율(%)", True)

    if len(data["questions"]) > 1:
        with st.container(border=True):
            st.markdown("#### 질문 비교")
            st.write("질문마다 학급 지표와 학생 상태가 어떻게 달라지는지 나란히 봅니다.")
            if st.button("질문 비교 실행", key=K("run-questions")):
                S.experiments[None] = sna.experiment_questions({q: result(1, q) for q in data["questions"]})
            if None in S.experiments:
                metrics, changed = S.experiments[None]
                table(metrics)
                st.write(f"질문에 따라 상태가 달라지는 학생은 {len(changed)}명입니다. {sna.CHECK}")
                if len(changed):
                    table(shown(changed))

    with st.container(border=True):
        st.markdown("#### 데이터가 말해주지 않는 것")
        st.markdown("- 학생이 스스로 답한 자기보고 데이터입니다. 실제 상호작용과 다를 수 있습니다.\n"
                    "- 응답한 날의 기분, 자리, 최근 사건이 반영됩니다.\n"
                    "- 다른 반, 학교 밖, 온라인 등 학급 밖 관계는 담기지 않습니다.\n"
                    "- 문항 표현과 선택 인원 제한이 결과를 바꿉니다.")


# ── B-8. 학급교육과정 연결 ────────────────────────────────────────────────
def curriculum_screen():
    d = sna.CURRICULUM_THRESHOLDS
    st.markdown("**예시 기준값**")
    st.caption("연구로 확정된 값이 아니라 예시입니다. 학급 상황에 맞게 바꾸세요. 기준을 바꿔도 같은 중점과제에 적어 둔 내용은 남습니다.")
    a, b, c, e, f = st.columns(5)
    th = {
        "reciprocity": a.number_input("상호 선택 비율 미만", 0.0, 1.0, step=0.05, key=W("th-reciprocity", d["reciprocity"])),
        "cross": b.number_input("그룹 간 선택 비율 미만", 0.0, 1.0, step=0.05, key=W("th-cross", d["cross"])),
        "need_count": c.number_input("관계 확인 필요(명) 이상", 1, 35, key=W("th-need", d["need_count"])),
        "need_ratio": e.number_input("관계 확인 필요(비율) 이상", 0.0, 1.0, step=0.05, key=W("th-ratio", d["need_ratio"])),
        "concentration": f.number_input("받은 선택 집중도 이상", 0.0, 1.0, step=0.05, key=W("th-concentration", d["concentration"])),
    }
    plan = pd.DataFrame(sna.curriculum(result()["metrics"], th))
    # 고친 칸은 중점과제별로 기억해 두었다가, 기준값이나 질문이 바뀌어 표가 다시 만들어져도 되살린다
    notes = S.setdefault("plan_notes", {})
    name = f"plan-{current_question()}-{tuple(th.values())}"
    S.editors = {k: v for k, v in S.editors.items() if not k.startswith("plan-") or k == name}
    if name not in S.editors:
        S.editors[name] = {"source": plan, "now": plan.apply(lambda row: pd.Series({**row, **notes.get(row["중점과제 후보"], {})}), axis=1)}
    st.markdown("**학급교육과정 연결 표**")
    edited = editor(name, plan, disabled=["진단 근거"], column_config={"교사 메모": st.column_config.TextColumn(width="medium")})
    for goal, (_, before), (_, after) in zip(plan["중점과제 후보"], plan.iterrows(), edited.iterrows()):
        notes[goal] = {c: after[c] for c in plan.columns[1:] if after[c] != before[c]}
    st.caption(f"활동은 예시입니다. {sna.CHECK}")
    csv_button("학급교육과정 연결 표 CSV 다운로드", edited, "학급교육과정_연결.csv", "plan-csv")


# ── 실행 ──────────────────────────────────────────────────────────────────
def results_page():
    st.title("분석 결과")
    key = W("screen", SCREENS[0])

    def stay():  # 켜진 버튼을 다시 눌러 선택이 풀리면 보던 화면을 유지한다
        S[key] = S[key] or S.screen

    screen = st.segmented_control("화면", SCREENS, key=key, on_change=stay, label_visibility="collapsed") or S.get("screen", SCREENS[0])
    S.refresh_editors |= S.get("screen") != screen
    S.screen = screen
    draw = [summary_screen, student_screen, metrics_screen, need_screen, teams_screen, compare_screen, experiments_screen, curriculum_screen]
    draw[SCREENS.index(screen)]()


if "nonce" not in S:
    S.nonce = uuid.uuid4().hex[:8]
for name, empty in (("raw", {}), ("mappings", {}), ("codes", {}), ("editors", {})):
    S.setdefault(name, empty)
hold(S.get("hidden", []))
try:
    sidebar()
    if S.get("data"):
        results_page()
    else:
        prepare_page()
finally:
    S.hidden = hold(keep_keys())
