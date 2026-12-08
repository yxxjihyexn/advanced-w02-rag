"""한 턴 처리: 강의자료 66쪽의 8단계

 1 질문 입력      : 질문 + 상담 상태 요약 + 최근 2~3턴 (Context Engineering)
 2 질의 재작성    ┐
 3 의도 분류      ├ Haiku 1번 (Function calling: 모델이 search_policy 등의 '인자'로 재작성·의도·특약을 채움)
 4 약관 검색      ┘ 실행은 우리 코드 (search_tool.py, 0.2초)
 5 근거 판정      : Haiku 1번, 조각마다 0/1/2점 (Rubric)
 6 답변 생성      ┐ Haiku 1번: 조건 대조(CoT) → 결론 → 인용 → 되묻기 → 상태 갱신
 7 구조화 출력    ┘ (Structured Outputs, schemas/answer.schema.json)
 8 화면 표시      : app.py

코드 쪽 안전장치
 - 인용(quote)이 실제 근거 원문에 있는지 글자 단위로 확인 (지어낸 인용 잡기)
 - 답했다고 했는데 확인된 인용이 하나도 없으면 상태를 낮추고 경고
"""
import json
import re
import time
from datetime import date
from collections import Counter
from pathlib import Path

from . import llm, search_tool

CHATBOT = Path(__file__).resolve().parents[1]
MAX_EVIDENCE = 4      # 답변 단계에 넘기는 근거 수 (2점 우선)
JUDGE_N = 10          # 근거 판정에 넘기는 후보 수


def prompt(name: str) -> str:
    return (CHATBOT / "prompts" / f"{name}.md").read_text(encoding="utf-8")


def schema(name: str) -> dict:
    return json.loads((CHATBOT / "schemas" / f"{name}.schema.json").read_text(encoding="utf-8"))


def fill(template: str, **kw) -> str:
    for k, v in kw.items():
        template = template.replace("{{" + k + "}}", str(v))
    return template


def new_state(customer_id: str = "") -> dict:
    return {"customer_id": customer_id, "customer": None, "topic": "", "customer_facts": [], "open_questions": [], "summary": ""}


def state_text(state: dict) -> str:
    if not any([state.get("customer_id"), state.get("topic"), state.get("summary")]):
        return "(없음 - 첫 질문)"
    s = {k: state[k] for k in ("customer_id", "topic", "customer_facts", "open_questions", "summary") if state.get(k)}
    if state.get("customer"):
        c = state["customer"]
        s["가입계약"] = c.get("contracts")
        s["계약일"] = f'{c.get("contract_date")} ({c.get("renewal")})'
    return json.dumps(s, ensure_ascii=False)


def recent_text(history: list[dict], n: int = 3) -> str:
    if not history:
        return "(없음)"
    out = []
    for h in history[-n:]:
        a = h["answer"].replace("\n", " ")
        out.append(f'상담사: {h["question"]}\n도우미: {a[:300]}')
    return "\n".join(out)


def customer_text(state: dict) -> str:
    c = state.get("customer")
    if not c:
        return "(정보 없음)"
    return (f'고객 {c["customer_id"]}, 가입: {", ".join(c["contracts"])}, 계약일 {c["contract_date"]} ({c["renewal"]}) / '
            f'코드가 계산한 기준일: {anniversaries(c["contract_date"])}')


def _plus_years(d: date, n: int) -> date:
    try:
        return d.replace(year=d.year + n)
    except ValueError:  # 2월 29일 → 다음 해 3월 1일
        return d.replace(year=d.year + n, month=3, day=1)


def anniversaries(contract_date: str) -> str:
    """LLM은 날짜 계산에 약하고 약관 속 예시 날짜를 베끼기도 하므로, 감액 기간의 경계 날짜를 코드가 계산해 넘긴다."""
    d = date.fromisoformat(contract_date)
    return " / ".join(f"계약일부터 {n}년 되는 날 {_plus_years(d, n)} (그 전날까지 '{n}년 미만')" for n in (1, 2))


def _bigrams(t: str) -> Counter:
    t = "".join(ch for ch in t if ch.isalnum())
    return Counter(t[i:i + 2] for i in range(len(t) - 1))


def quote_in(quote: str, text: str) -> float:
    """인용 글자쌍(bigram)이 근거 원문에 들어 있는 비율 (대회 채점과 같은 방식)"""
    q, t = _bigrams(quote), _bigrams(text)
    tot = sum(q.values())
    return sum(min(c, t[b]) for b, c in q.items()) / tot if tot else 0.0


# ---------------- 2~4. 질의 재작성 + 의도 분류 + 도구 호출 ----------------
LABEL = {"think": "질문 이해 중", "search": "약관 검색 중", "contract": "계약 확인 중", "clause": "약관 검색 중",
         "judge": "후보 조항 매칭 중", "nosearch": "답변 생성 중", "answer": "답변 생성 중", "check": "",
         "show_plan": "", "show_answer": "",
         "script": "안내 멘트 생성 중", "script_retry": "빠진 금액 재생성 중"}


def say(trace: dict, key: str, detail: str = ""):
    """(도전 기법: 스트리밍) 진행 상황 알림. 화면에는 짧은 제목(LABEL)만 바로 보여 주고,
    검색어·조항 수 같은 세부 내용은 시각과 함께 진행 기록에만 남긴다. 제목이 ""인 단계(순식간에 끝나는 코드 검사)는 화면에 안 띄움."""
    label = LABEL.get(key, key)
    trace.setdefault("progress", []).append({"sec": round(time.time() - trace["t0"], 2), "key": key,
                                             "msg": label or "코드 검사", "detail": detail})
    if label and trace.get("on_progress") and not (trace["progress"][:-1] and trace["progress"][-2]["msg"] == label):
        trace["on_progress"](label)


# ---------------- v24: 상담사가 말하지 않은 계약 이름 걷어내기 (코드 안전장치) ----------------
# 첫 단계가 "보철치료보장특약의 대출 한도는?"처럼 상담사가 말하지 않은 계약 하나로 질문을 좁히면
# 검색이 그 계약 조각을 앞으로 당기고(contract 인자), 답변도 그 계약 기준으로만 답한다. 프롬프트 규칙(v19)은 효과가 없어서 코드로 막는다.
_CNAME = r"(?:[가-힣A-Za-z0-9]{2,}특약[A-Za-z0-9]*|주계약|보통약관)(?:\s?\([^)]*\))?"
_CNAME_RE = re.compile(_CNAME)
_PARTICLE = r"(?:에서는|에서도|에서|에는|에도|의|은|는|상)?"  # 범위를 좁히는 말만. "주계약을 부활"처럼 목적어·주어면 지우지 않음
_KEEP_AFTER = r"(?![을를이가과와로도만(])(?!에(?![서는도]))(?!\s?(?:가입|및|등|또는|이나|[·,、/)]))"  # "주계약 가입", "주계약 및 ○○특약", 괄호 안 나열은 배경 정보라 둠
_SCOPE_RE = re.compile(rf"(?<![·,、/(])(?<![·,、/] )(?:가입한\s)?({_CNAME}){_KEEP_AFTER}{_PARTICLE}\s*(?![·,、/])")


def _ckey(name: str) -> str:
    """계약 이름 → 비교용 열쇠: 주계약·보통약관은 '주계약', 특약은 앞 4글자"""
    n = re.sub(r"\s?\(.*", "", name)
    return "주계약" if n in ("주계약", "보통약관") else "특약:" + n.replace("특약", "")[:4]


def said_keys(said: str) -> set[str]:
    """상담사가 한 말(이번 질문 + 앞 질문들)에서 직접 가리킨 계약. '특약'이라고만 해도 특약은 모두 허용"""
    keys = {_ckey(m) for m in _CNAME_RE.findall(said)}
    if re.search(r"주계약|보통약관|기본\s?계약", said):
        keys.add("주계약")
    if "특약" in said:
        keys.add("특약:*")
    return keys


def unsaid_names(text: str, said: str) -> list[str]:
    """text에 나온 계약 이름 중 상담사가 말하지 않은 것"""
    ok = said_keys(said)
    out = []
    for m in _CNAME_RE.findall(text or ""):
        k = _ckey(m)
        if k in ok or (k.startswith("특약:") and "특약:*" in ok):
            continue
        out.append(m)
    return list(dict.fromkeys(out))


def scrub_text(text: str, said: str) -> str:
    """상담사가 말하지 않은 계약 '하나'로 범위를 좁힌 표현만 지운다. 계약이 둘 이상 나오면(비교·둘 다) 건드리지 않음.
    '주계약·보철치료보장특약' 같은 나열(가입 내역 설명)도 건드리지 않음."""
    names = unsaid_names(text, said)
    if not names or len({_ckey(m) for m in _CNAME_RE.findall(text)}) >= 2:
        return text
    bad = {_ckey(m) for m in names}
    new = _SCOPE_RE.sub(lambda m: "" if _ckey(m.group(1)) in bad else m.group(0), text)
    return re.sub(r"\s{2,}", " ", new).strip() or text


def scrub_search_args(args: dict, said: str) -> tuple[dict, dict]:
    """search_policy 인자에서 말하지 않은 계약 이름을 걷어낸다. (새 인자, 기록)"""
    a = dict(args)
    log = {"names": unsaid_names(" ".join([a.get("standalone_question", ""), a.get("query", ""), a.get("contract", "")]), said)}
    c = a.get("contract", "")
    if c and c != "모름" and unsaid_names(c, said):
        a["contract"] = "모름"
    for f in ("standalone_question", "query"):
        if a.get(f):
            a[f] = scrub_text(a[f], said)
    log["changed"] = {f: [args.get(f, ""), a.get(f, "")] for f in ("standalone_question", "query", "contract") if args.get(f, "") != a.get(f, "")}
    return a, log


def plan_and_search(question: str, state: dict, history: list[dict], trace: dict) -> dict:
    messages = [{"role": "user", "content": fill(prompt("plan_user"), state=state_text(state),
                                                 recent_turns=recent_text(history), question=question)}]
    if state.get("customer_id") and not state.get("customer"):
        messages[0]["content"] += f"\n(참고: 상담 중인 고객번호 {state['customer_id']})"
    plan = {"standalone_question": question, "intent": "", "contract": "", "searches": [], "hits": [], "hit_lists": []}
    said = " ".join([h["question"] for h in history] + [question])  # 상담사가 지금까지 한 말
    for _round in range(3):
        r, u = llm.call_tools("2-4 재작성·의도·도구선택", prompt("plan_system"), messages, search_tool.TOOLS)
        trace["usage"].append(u)
        calls = [b for b in r.content if b.type == "tool_use"]
        if not calls:
            break
        results, need_more = [], False
        for b in calls:
            args = b.input
            if b.name == "search_policy":  # v24: 상담사가 말하지 않은 계약 이름 걷어내기
                args, log = scrub_search_args(b.input, said)
                trace.setdefault("scrub", []).append(log)
                say(trace, "search", f'검색어 "{args.get("query", "")}"')
            elif b.name == "get_contract":
                say(trace, "contract", "고객 가입 계약 조회")
            elif b.name == "get_clause":
                say(trace, "clause", "조항 전문 조회")
            t0 = time.time()
            out = search_tool.run_tool(b.name, args)
            sec = round(time.time() - t0, 2)
            trace["tools"].append({"name": b.name, "args": args, "sec": sec,
                                   "n": len(out) if isinstance(out, list) else None})
            if b.name in ("search_policy", "no_search"):
                plan["standalone_question"] = args.get("standalone_question") or question
                plan["intent"] = args.get("intent", plan["intent"])
            if b.name == "search_policy":
                plan["contract"] = args.get("contract", "")
                plan["searches"].append(args.get("query", ""))
            if isinstance(out, list):
                plan["hit_lists"].append(out)
            if b.name == "get_contract":
                if "error" not in out:
                    state["customer"] = out
                need_more = True  # 계약 정보를 보고 다시 검색하도록 결과를 돌려준다
            results.append({"type": "tool_result", "tool_use_id": b.id,
                            "content": json.dumps(out if b.name == "get_contract" else {"검색결과": len(out) if isinstance(out, list) else 0}, ensure_ascii=False)})
        if not need_more:
            break
        messages += [{"role": "assistant", "content": r.content}, {"role": "user", "content": results}]
    if not plan["intent"]:  # 모델이 도구를 안 불렀으면: 안전하게 원래 질문으로 검색
        plan["intent"] = "보장여부"
        plan["hits"] = search_tool.search_policy(question)
        trace["tools"].append({"name": "search_policy(대체)", "args": {"query": question}, "sec": 0, "n": len(plan["hits"])})
    # 검색을 여러 번 했으면(비교 질문) 결과 목록을 번갈아 섞고 중복 제거 → 양쪽 근거가 고루 판정에 올라가게
    lists = plan["hit_lists"] or [plan["hits"]]
    uniq, seen = [], set()
    for rank in range(max(len(l) for l in lists) if lists else 0):
        for l in lists:
            if rank < len(l) and l[rank]["chunk_id"] not in seen:
                seen.add(l[rank]["chunk_id"])
                uniq.append(l[rank])
    plan["hits"] = uniq[:JUDGE_N]
    return plan


# ---------------- 5. 근거 판정 (Rubric 0/1/2) ----------------
def judge(question: str, hits: list[dict], state: dict, trace: dict) -> list[dict]:
    if not hits:
        return []
    passages = "\n".join(
        f'<passage n="{i + 1}" contract="{h["contract"]}" article="{h["article"]}" page="{h["page"]}">\n{h["text"]}\n</passage>'
        for i, h in enumerate(hits))
    out, u = llm.call_json("5 근거판정", prompt("judge_system"),
                           fill(prompt("judge_user"), question=question, customer=customer_text(state), passages=passages),
                           schema("judge"))
    trace["usage"].append(u)
    sc = {c["n"] - 1: c for c in out["checks"]}
    for i, h in enumerate(hits):
        h["score"] = sc.get(i, {}).get("score", 0)
        h["reason"] = sc.get(i, {}).get("reason", "")
    return hits


# ---------------- 6~7. 답변 생성 + 구조화 출력 ----------------
def answer(plan: dict, evidence: list[dict], state: dict, history: list[dict], trace: dict) -> dict:
    ev = "\n".join(
        f'<evidence id="{h["eid"]}" contract="{h["contract"]}" article="{h["article"]}" page="{h["page"]}" score="{h["score"]}">\n{h["text"]}\n</evidence>'
        for h in evidence) or "(근거 없음)"
    out, u = llm.call_json("6-7 답변·구조화출력", prompt("answer_system"),
                           fill(prompt("answer_user"), state=state_text(state), recent_turns=recent_text(history),
                                customer=customer_text(state), question=plan["standalone_question"],
                                intent=plan["intent"], evidence=ev),
                           schema("answer"), max_tokens=4000)
    trace["usage"].append(u)
    return out


NUM = re.compile(r"\d+(?:\.\d+)?")
PCT = re.compile(r"([가-힣A-Za-z]+)의\s*(\d+(?:\.\d+)?)\s*%")  # "특약보험가입금액의 0.5%" → (기준, 숫자)
# 지급률(특약보험가입금액의 0.5%·1%)과 감액 비율(보험금의 50%·100%)을 섞어 쓴 표현 → 잘못 안내 위험
PCT_MIX = [
    (re.compile(r"가입금액의\s*(?:50|100)\s*%"), "감액 비율(50%·100%)을 가입금액 기준에 붙임"),
    (re.compile(r"\d+(?:\.\d+)?\s*%\s*(?:감액|삭감)\s*없이"), "'감액 없이' 앞에 % 숫자"),
    (re.compile(r"보험금의\s*\d(?:\.\d+)?\s*%"), "지급률(0.5%·1% 등)을 보험금 기준에 붙임"),
]


def pct_mix(text: str) -> list[str]:
    return [f"{why}: '{m.group(0)}'" for rx, why in PCT_MIX for m in rx.finditer(text)]


# 날짜: 약관 속 설명용 예시 날짜(예: 2027.04.01)를 고객 날짜처럼 답에 옮겨 쓰는 오류 검사
DATE = re.compile(r"(20\d\d)\s*(?:[-.]|년)\s*(\d{1,2})\s*(?:[-.]|월)\s*(\d{1,2})")


def dates_in(text: str) -> set[tuple[int, int, int]]:
    return {(int(y), int(m), int(d)) for y, m, d in DATE.findall(text)}


def example_dates(answer: str, evidence_texts: list[str], customer: dict | None) -> list[str]:
    """답변 날짜 중 약관 근거 글에 그대로 있는 날짜 = 예시를 베낀 것 (실제 고객 날짜는 약관에 있을 수 없음).
    고객 계약일과 같은 날짜는 제외."""
    own = dates_in(customer["contract_date"]) if customer else set()
    ev = set().union(*[dates_in(t) for t in evidence_texts]) if evidence_texts else set()
    return [f"{y}.{m:02d}.{d:02d}" for y, m, d in sorted(dates_in(answer) & ev - own)]


SCRIPT_MAX = 100  # 고객 안내 멘트 글자 수 목표 (소리 내 읽어 약 15초)
SCRIPT_MAX_SPLIT = 130  # 경우를 나눠 답할 때만 허용하는 상한


def customer_script(plan: dict, out: dict, trace: dict, trows: list[dict] | None = None) -> dict | None:
    """(도전 기법) 고객 안내 멘트: 답변이 나온 뒤 Haiku를 한 번 더 불러 고객에게 읽어 줄 말로 바꾼다 (Prompt chaining).
    되묻기(need_info) 턴은 follow_up_question이 이미 고객용 질문이라 만들지 않는다.
    (v21) 답변에 같은 치료의 계약별 금액이 있는데 멘트에서 한 계약이 빠지면 → 빠진 계약을 알려 주고 한 번 다시 쓰게 하고,
    그래도 빠지면 코드가 색인 숫자로 한 문장을 덧붙인다."""
    if out["answer_status"] == "need_info":
        return None
    user = fill(prompt("script_user"), question=plan["standalone_question"], answer=out["answer"])

    def gen(extra: str = "") -> dict:
        s, u = llm.call_json("9 고객 안내 멘트", prompt("script_system"), user + extra, schema("script"), max_tokens=1500)
        trace["usage"].append(u)
        return s

    need = amount_group_rows(out["answer"], trows or [])
    sc = gen()
    miss_first = script_missing_contracts(sc["script"], need)
    retried = appended = False
    if miss_first:
        retried = True
        say(trace, "script_retry", f"빠진 계약: {', '.join(miss_first)}")
        sc = gen(f"\n<feedback>이전 멘트에서 {', '.join(miss_first)}의 금액이 빠졌습니다. "
                 f"답변에 나온 계약별 금액을 계약 이름과 함께 모두 넣어 다시 쓰세요.</feedback>")
        miss2 = script_missing_contracts(sc["script"], need)
        if miss2:
            appended = True
            sc["script"] = sc["script"].rstrip() + "".join(
                " " + contract_rate_sentence(r) for r in need if r["contract"] in miss2)
    miss_final = script_missing_contracts(sc["script"], need)
    # 코드 검사: 답변에 없는 숫자가 멘트에 새로 생기지 않았는지, 풀어 준다던 용어가 실제 멘트에 있는지
    new_nums = sorted({float(x) for x in NUM.findall(sc["script"])} - {float(x) for x in NUM.findall(out["answer"])})  # 06과 6은 같은 숫자로
    missing_terms = [t["term"] for t in sc["terms"] if t["term"].replace(" ", "") not in sc["script"].replace(" ", "")]
    # % 기준 검사: 답변의 "특약보험가입금액의 0.5%"가 멘트에서 "보험금의 0.5%"처럼 다른 기준으로 바뀌면 표시
    base_ans: dict[str, set] = {}
    for b, n in PCT.findall(out["answer"]):
        base_ans.setdefault(n, set()).add(b)
    base_mismatch = [f"{b}의 {n}%" for b, n in PCT.findall(sc["script"])
                     if n in base_ans and not any(b in a or a in b for a in base_ans[n])]
    return {**sc, "new_numbers": new_nums, "missing_terms": missing_terms, "base_mismatch": base_mismatch,
            "contracts_needed": [r["contract"] for r in need], "missing_contracts_first": miss_first,
            "retried": retried, "appended": appended, "missing_contracts_final": miss_final,
            "length": len(sc["script"]),
            "over_target": len(sc["script"]) > SCRIPT_MAX, "too_long": len(sc["script"]) > SCRIPT_MAX_SPLIT}


# ---------------- 금액 조항 색인 (data/benefit_index.json, 원본 PDF 표와 대조해 정리) ----------------
BENEFIT = json.loads((CHATBOT / "data" / "benefit_index.json").read_text(encoding="utf-8"))
MAX_BENEFIT = 4


def _nos(t: str) -> str:
    return t.replace(" ", "")


def benefit_text(r: dict) -> str:
    t = f'{r["treatment"]} 보험금 ({r["contract"]}): {r["unit"]} {r["rate"]}.'
    for x in r["reduced"]:
        t += f' 다만 {x["period"]}에 {x["cause"]}이면 {x["rate"]}.'
    return t


def benefit_rows(text: str, customer: dict | None) -> list[dict]:
    """질문에 나온 치료(별칭 포함)의 금액 줄을 고른다. 고객이 있으면 고객이 가입한 계약 줄만.
    같은 치료가 여러 계약에 있으면(예: 크라운 = 주계약 + 크라운치료보장특약) 모두 들어간다 → 한쪽 금액만 찾아오는 문제를 막음."""
    q = _nos(text)
    rows = [r for r in BENEFIT["rows"] if any(_nos(a) in q for a in r["aliases"])]
    if customer:
        mine = [_nos(c) for c in customer["contracts"]]
        rows = [r for r in rows if any(_nos(r["contract"]).startswith(m[:8]) or m.startswith(_nos(r["contract"])[:8]) for m in mine)]
    out = []
    for k, r in enumerate(rows[:MAX_BENEFIT], 1):
        out.append({"eid": f"T{k}", "contract": r["contract"], "article": "보험금 지급기준표 (금액 조항 색인)", "page": r["page"],
                    "pages": [r["page"]], "score": 2, "reason": "금액 조항 색인", "text": benefit_text(r), "benefit_id": r["id"],
                    "treatment": r["treatment"], "rates": [r["rate"]] + [x["rate"] for x in r["reduced"]],
                    "reduced": r["reduced"]})
    return out


def _row_rates(r: dict) -> list[str]:
    return r.get("rates") or [r["rate"]] + [x["rate"] for x in r["reduced"]]


def _contract_words(contract: str) -> list[str]:
    """멘트에서 그 계약을 가리킨다고 볼 말"""
    if contract.startswith("주계약"):
        return ["주계약", "보통약관"]
    base = contract.replace("보장특약", "")  # 크라운치료보장특약 → 크라운치료
    return [contract, base + "특약", base.replace("치료", "") + "특약", "특약보험가입금액"]


def amount_group_rows(answer_text: str, trows: list[dict]) -> list[dict]:
    """답변에 금액이 나온 치료 중 여러 계약에 걸친 것(예: 크라운)의 색인 줄 → 멘트에도 계약마다 금액이 있어야 함"""
    a = _nos(answer_text)
    groups: dict[str, list[dict]] = {}
    for t in trows:
        groups.setdefault(t["treatment"], []).append(t)
    return [r for rows in groups.values() if len({x["contract"] for x in rows}) >= 2
            and any(_nos(x) in a for y in rows for x in _row_rates(y)) for r in rows]


def script_missing_contracts(script: str, rows: list[dict]) -> list[str]:
    """측정기 겸 검사기: 멘트에 (계약을 가리키는 말) + (그 계약의 % 숫자 하나)가 둘 다 있어야 그 계약 금액을 말한 것으로 본다.
    예) "크라운치료보장특약 … 0.5% … 1%"만 있으면 주계약은 빠진 것"""
    s = _nos(script)
    miss = []
    for r in rows:
        nums = {re.search(r"([\d.]+)%", x).group(1) for x in _row_rates(r)}
        named = any(_nos(w) in s for w in _contract_words(r["contract"]))
        if not (named and any(f"{n}%" in s for n in nums)):
            miss.append(r["contract"])
    return miss


def contract_rate_sentence(r: dict) -> str:
    """멘트 보충 문장 (숫자는 색인 그대로)"""
    name = "주계약" if r["contract"].startswith("주계약") else r["contract"]
    red = r.get("reduced") or []
    if not red:
        return f"{name}에서도 {r['rates'][0]}가 나옵니다."
    m = re.search(r"\d+년 미만", red[0]["period"])
    return (f"{name}에서도 {r['rates'][0]}가 나오며, "
            f"가입 {m.group(0) if m else red[0]['period']}에 질병이 원인이면 {red[0]['rate']}입니다.")


def supplement_missing_rates(out: dict, trows: list[dict]) -> list[str]:
    """(v20) 같은 치료가 여러 계약에 있는데 답변에 한 계약 금액만 나오면, 빠진 계약의 색인 줄을 코드가 답변 끝에 덧붙인다.
    숫자는 사용자가 원본 PDF와 대조한 색인 그대로라 AI가 만들어 낸 숫자가 아니다. 인용도 함께 추가(원문 = 색인 문장)."""
    a = _nos(out["answer"])
    groups: dict[str, list[dict]] = {}
    for t in trows:
        groups.setdefault(t["treatment"], []).append(t)
    add = []
    for rows in groups.values():
        if len({r["contract"] for r in rows}) < 2:
            continue
        if not any(_nos(x) in a for r in rows for x in r["rates"]):  # 금액을 묻는 답이 아니면 건드리지 않음
            continue
        add += [r for r in rows if _nos(r["rates"][0]) not in a]
    if add:
        out["answer"] += "\n\n📌 **같은 치료를 보장하는 다른 계약 금액** (금액 조항 색인)\n" + "\n".join(
            f"- {r['text']} [{r['eid']}]" for r in add)
        out["citations"] += [{"evidence_id": r["eid"], "quote": r["text"]} for r in add]
    return [r["benefit_id"] for r in add]


def missing_contract_rates(answer_text: str, trows: list[dict]) -> list[str]:
    """색인에서 넣은 계약 중 기본 지급률이 답변에 안 나온 계약 → 한쪽 금액만 안내할 위험"""
    a = _nos(answer_text)
    return sorted({t["contract"] for t in trows if _nos(t["rates"][0]) not in a})


def run_turn(question: str, state: dict, history: list[dict], on_progress=None, on_partial=None) -> dict:
    """on_progress: 화면이 넘겨 주는 함수. 단계가 바뀔 때마다 진행 메시지 한 줄을 받는다 (도전 기법: 스트리밍).
    on_partial(kind, data): 준비된 결과부터 먼저 보여 주기. kind="plan"(이해한 질문·분류) → "answer"(검사를 마친 본문) → 끝에 전체."""
    t0 = time.time()
    trace = {"usage": [], "tools": [], "t0": t0, "on_progress": on_progress, "progress": []}
    say(trace, "think")
    plan = plan_and_search(question, state, history, trace)
    if on_partial:
        on_partial("plan", {"standalone_question": plan["standalone_question"], "intent": plan["intent"], "contract": plan["contract"]})
    say(trace, "show_plan", "이해한 질문·분류 표시")
    no_search = plan["intent"] in ("가입내역", "약관외", "인사_잡담", "정보부족") and not plan["hits"]
    if no_search:
        say(trace, "nosearch", "약관 검색이 필요 없는 질문")
    else:
        say(trace, "judge", f"후보 조항 {len(plan['hits'])}개")
    # v25 근거 이어 쓰기: 앞 턴에서 2점 받은 근거 중 이번 검색에 없는 것을 후보 끝에 붙여 이번 질문 기준으로 다시 판정
    carried = []
    if not no_search:
        have = {h["chunk_id"] for h in plan["hits"]}
        carried = [dict(c, carried=True) for c in state.get("carry", []) if c["chunk_id"] not in have]
        plan["hits"] = plan["hits"] + carried
    judged = [] if no_search else judge(plan["standalone_question"], plan["hits"], state, trace)
    good = sorted([h for h in judged if h["score"] >= 1], key=lambda h: -h["score"])[:MAX_EVIDENCE]
    for k, h in enumerate(good, 1):
        h["eid"] = f"E{k}"
    # 금액 조항 색인: 질문의 치료가 고객 계약의 금액 조항에 있으면, 해당 계약 줄을 모두 근거(T1…)로 앞에 넣는다
    trows = [] if no_search else benefit_rows(plan["standalone_question"] + " " + question, state.get("customer"))
    good = trows + good
    if not no_search:
        where = ", ".join(dict.fromkeys(f'{h["contract"].split("(")[0]} {h["page"]}쪽' for h in good if not h["eid"].startswith("T")))
        extra = f" + 금액표 {len(trows)}줄" if trows else ""
        say(trace, "answer", f"근거 {len(good) - len(trows)}개 ({where or '해당 없음'}{extra})")
    out = answer(plan, good, state, history, trace)
    say(trace, "check", "인용·금액·날짜 코드 검사")
    supplemented = supplement_missing_rates(out, trows) if out["answer_status"] in ("answered", "partial") else []

    # --- 코드 안전장치: 인용 확인 ---
    by_id = {h["eid"]: h for h in good}
    cites = []
    for c in out["citations"]:
        h = by_id.get(c["evidence_id"])
        cov = quote_in(c["quote"], h["text"]) if h else 0.0
        cites.append({**c, "verified": cov >= 0.8, "coverage": round(cov, 2),
                      "contract": h["contract"] if h else "?", "article": h["article"] if h else "?",
                      "page": h["page"] if h else None})
    warnings = []
    contract_only = plan["intent"] == "가입내역" and state.get("customer")  # 가입 내역 답은 약관이 아니라 계약 데이터가 근거
    if out["answer_status"] in ("answered", "partial") and not any(c["verified"] for c in cites) and not contract_only:
        warnings.append("답변에 확인된 약관 인용이 없습니다 → '근거 부족'으로 낮춤")
        out["answer_status"] = "no_evidence"
    if any(not c["verified"] for c in cites):
        warnings.append(f"원문과 다른 인용 {sum(not c['verified'] for c in cites)}개 (화면에 표시)")
    # 답변 본문 검사는 모두 멘트보다 먼저 → 검사를 마친 본문을 먼저 보여 줄 수 있음
    exd = example_dates(out["answer"], [h["text"] for h in good], state.get("customer"))
    if exd:
        warnings.append(f"약관 속 예시 날짜 {exd}가 답변에 있음 → 고객 계약일로 다시 계산 필요")
    miss = missing_contract_rates(out["answer"], trows) if len({t["contract"] for t in trows}) >= 2 else []
    if miss and out["answer_status"] in ("answered", "partial"):
        warnings.append(f"같은 치료를 보장하는 다른 계약의 금액이 답변에 없음 {miss} → 상담사 확인 필요")
    mix = pct_mix(out["answer"])
    if mix:  # 드물지만(지난 평가 528개 중 4개) 잘못 안내로 이어지므로 매번 코드로 검사
        warnings.append(f"지급률과 감액 비율을 섞은 표현 {mix} → 상담사 확인 필요")
    if on_partial:
        on_partial("answer", {"out": out, "intent": plan["intent"], "citations": cites, "warnings": list(warnings),
                              "evidence": good, "sec": round(time.time() - t0, 2)})
    say(trace, "show_answer", "검사를 마친 본문 표시")
    n_answer_warnings = len(warnings)  # 이 앞은 본문 경고, 뒤는 멘트 경고 (화면에서 나눠 표시)

    if out["answer_status"] != "need_info":
        say(trace, "script")
    script = customer_script(plan, out, trace, trows)
    mix_s = pct_mix(script["script"]) if script else []
    if mix_s:
        warnings.append(f"지급률과 감액 비율을 섞은 표현 {mix_s} → 상담사 확인 필요 (고객 안내 멘트)")
    if script and script["base_mismatch"]:
        warnings.append(f"고객 안내 멘트의 % 기준이 답변과 다름 {script['base_mismatch']} → 상담사 확인 필요")
    if script and script["new_numbers"]:
        warnings.append(f"고객 안내 멘트에 답변에 없는 숫자 {script['new_numbers']} → 상담사 확인 필요")

    # --- 8. 상태 갱신 ---
    if not no_search:  # 이번 턴 2점 근거(금액표 T 제외)를 다음 턴으로 넘김. 화면·프롬프트 상태 글에는 안 나옴
        state["carry"] = [{k: h[k] for k in ("chunk_id", "contract", "article", "page", "text") if k in h}
                          for h in judged if h["score"] == 2][:MAX_EVIDENCE]
    su = out["state_update"]
    state.update({"topic": su["topic"], "customer_facts": su["customer_facts"][:8],
                  "open_questions": su["open_questions"][:4], "summary": su["summary"]})
    return {"question": question, "standalone_question": plan["standalone_question"], "intent": plan["intent"],
            "contract": plan["contract"], "searches": plan["searches"], "tools": trace["tools"], "scrub": trace.get("scrub", []),
            "carried": [{"chunk_id": h["chunk_id"], "score": h["score"], "eid": h.get("eid", "")} for h in carried],
            "judged": judged, "evidence": good, "benefit_rows": [t["benefit_id"] for t in trows], "supplemented": supplemented, "out": out, "citations": cites, "warnings": warnings, "n_answer_warnings": n_answer_warnings, "script": script,
            "usage": trace["usage"], "progress": trace["progress"] + [{"sec": round(time.time() - t0, 2), "key": "done", "msg": "답변이 준비됐어요", "detail": ""}],
            "total_sec": round(time.time() - t0, 2)}
