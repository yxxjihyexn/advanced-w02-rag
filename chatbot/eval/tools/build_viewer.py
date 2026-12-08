r"""평가 결과 JSON(실제 실행한 8개 시나리오 x 3턴) → Streamlit 없이 볼 수 있는 챗봇 화면 HTML
실행 (chatbot 폴더에서):
  ..\..\..env\Scripts\python.exe eval	oolsuild_viewer.py evalesults_v24a.json eval\scenarios.json data\customers.json eval	ools\out\chatbot_viewer.html
결과 HTML에는 약관 문장이 들어 있어 eval/tools/out/ 은 gitignore 대상."""
import html, json, re, sys
from pathlib import Path

res, scen, cust, out = map(Path, sys.argv[1:5])
d = json.loads(res.read_text(encoding="utf-8"))
S = json.loads(scen.read_text(encoding="utf-8"))["scenarios"]
C = json.loads(cust.read_text(encoding="utf-8"))
E = lambda x: html.escape(str(x))
STATUS = {"answered": ("답변", "ok"), "partial": ("일부 답변", "part"), "need_info": ("고객 확인 필요", "info"),
          "no_evidence": ("근거 없음", "bad"), "out_of_scope": ("약관 범위 밖", "gray")}


def md(text):
    out, ul = [], False
    for line in text.split("\n"):
        s = line.strip()
        h = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", E(s))
        h = re.sub(r"\[(E\d+|T\d+)\]", r'<span class="ref">\1</span>', h)
        if s.startswith("- "):
            if not ul: out.append("<ul>"); ul = True
            out.append(f"<li>{h[2:]}</li>")
        else:
            if ul: out.append("</ul>"); ul = False
            if s: out.append(f"<p>{h}</p>")
    if ul: out.append("</ul>")
    return "".join(out)


def turn_html(sid, r):
    lab, cls = STATUS.get(r["status"], (r["status"], "gray"))
    seen, chips, evs = set(), [], []
    for c in r["citations"]:
        k = (c["evidence_id"], c["page"])
        if k in seen: continue
        seen.add(k)
        con = str(c["contract"]).split("(")[0]
        chips.append(f'<span class="chip{"" if c.get("verified") else " bad"}">{E(c["evidence_id"])} · {E(con)} {E(c["page"])}쪽</span>')
        evs.append(f'<div class="ev"><b>{E(c["evidence_id"])}</b> {E(con)} · {E(c["article"])} · {E(c["page"])}쪽'
                   f'{"" if c.get("verified") else " <span class=\"pill bad\">원문 불일치</span>"}<div class="quote">“{E(c.get("quote", ""))}”</div></div>')
    sc = r.get("script") or {}
    terms = " · ".join(f"{E(t['term'])} = {E(t['plain'])}" for t in sc.get("terms", []))
    warn = "".join(f'<div class="warn">⚠️ {E(w)}</div>' for w in r.get("warnings", []))
    fu = r["out_full"].get("follow_up_question") or ""
    script = ""
    if sc.get("script"):
        script = (f'<div class="script"><div class="st">🗣️ 고객에게 이렇게 안내하세요</div><div class="ss">{E(sc["script"])}</div>'
                  + (f'<div class="terms">풀어 준 용어 · {terms}</div>' if terms else "") + "</div>")
    check = f'<span class="check">📋 상담사 확인 필요 · {E(sc["counselor_check"])}</span>' if sc.get("counselor_check") else ""
    return f'''
<div class="msg user" id="{sid}-t{r["turn"]}"><div class="bubble">{E(r["q"])}</div><div class="av u">상담사</div></div>
<div class="msg bot"><div class="av b">AI</div><div class="body">
  <div class="plan"><b>이렇게 이해했어요</b><span class="pill gray">{E(r["intent"])}</span><div>{E(r["standalone"])}</div></div>
  <div class="meta"><span class="pill {cls}">{lab}</span><span class="pill gray">{r["sec"]:.1f}초</span></div>
  <div class="card">{md(r["answer"])}{f'<p class="fu">❓ {E(fu)}</p>' if fu else ""}<div class="chips">{"".join(chips)}</div></div>
  {warn}{script}{check}
  <details><summary>근거 · 답변에 쓴 조항 {len(evs)}개</summary><div class="det">{"".join(evs)}</div></details>
</div></div>'''


rows = d["rows"]
panes, items = [], []
for i, sc in enumerate(S):
    sid = f"s{i}"
    rs = sorted([r for r in rows if r["scenario"] == sc["id"]], key=lambda r: r["turn"])
    cu = C.get(sc["customer"], {})
    st = rs[-1]["out_full"].get("state_update") or {}
    ok = sum(r["ideal_ok"] and r["key_ok"] and r["cite_ok"] and r["status_ok"] for r in rs)
    name = sc["id"].split("_", 1)[1].replace("_", " ")
    items.append(f'<button class="scn{" on" if i == 0 else ""}" data-s="{sid}" type="button"><b>{E(sc["id"].split("_")[0])}</b> {E(name)}'
                 f'<span class="sc {"ok" if ok == len(rs) else "ng"}">{ok}/{len(rs)}</span></button>')
    grade = "".join(f'<li>{r["turn"]}턴 · {"✅" if r["status_ok"] and r["ideal_ok"] else "❌"} 상태 {"✅" if r["cite_ok"] else "❌"} 인용 {"✅" if r["key_ok"] else "❌"} 핵심어</li>' for r in rs)
    side = f'''<div class="side-card"><b>{E(cu.get("customer_id", sc["customer"]))}</b> · 피보험자 {E(cu.get("insured_age", "-"))}세<br>계약일 {E(cu.get("contract_date", "-"))} ({E(cu.get("renewal", "-"))})
{"".join(f"<div>· {E(x)}</div>" for x in cu.get("contracts", []))}</div>
<h3>대화 상태 요약 (3턴 후)</h3><div class="sum"><b>주제</b> {E(st.get("topic") or "-")}</div><div class="sum" style="margin-top:4px">{E(st.get("summary") or "")}</div>
<h3>확인된 사실</h3><ul>{"".join(f"<li>{E(x)}</li>" for x in st.get("customer_facts", []))}</ul>
<h3>확인할 것</h3><ul>{"".join(f"<li>{E(x)}</li>" for x in st.get("open_questions", []))}</ul>
<h3>자동 채점</h3><ul class="grade">{grade}</ul>'''
    nav = "".join(f'<a href="#{sid}-t{r["turn"]}">{r["turn"]}턴</a>' for r in rs)
    panes.append(f'<section class="pane{" on" if i == 0 else ""}" id="{sid}" data-last="{sid}-t{rs[-1]["turn"]}"><template class="side">{side}</template><template class="nav">{nav}</template>'
                 f'<div class="inner">{"".join(turn_html(sid, r) for r in rs)}</div></section>')

sm = d["summary"]
page = f'''
<title>치아보험 약관 상담 도우미 · 실행 기록</title>
<link href="https://fonts.googleapis.com/css2?family=Noto+Sans+KR:wght@400;500;700;800&display=swap" rel="stylesheet">
<style>
:root{{color-scheme:light;--blue:#0046FF;--ink:#24272D;--soft:#5C6068;--line:#DCE3EF;--tint:#F3F6FB}}
*{{box-sizing:border-box;min-width:0}}html,body{{height:100%}}
body{{margin:0;background:#fff;color:var(--ink);font:15px/1.6 'Noto Sans KR',system-ui,sans-serif;overflow:hidden}}
.app{{display:grid;grid-template-columns:300px minmax(0,1fr);grid-template-rows:100%;height:100%}}
aside{{background:var(--tint);padding:22px 18px;overflow:auto}}
aside h2{{font-size:17px;margin:0 0 10px}}aside h3{{font-size:14px;margin:18px 0 6px}}
.scn{{display:flex;align-items:center;gap:6px;width:100%;text-align:left;background:#fff;border:1px solid var(--line);border-radius:10px;padding:7px 10px;margin:0 0 6px;font:inherit;font-size:13.5px;color:var(--ink);cursor:pointer}}
.scn b{{color:var(--soft);font-weight:600}}.scn .sc{{margin-left:auto;font-size:12px;font-weight:700;border-radius:20px;padding:0 8px}}
.sc.ok{{background:#E3F5EA;color:#0A7A3E}}.sc.ng{{background:#FDE8E7;color:#B42318}}
.scn.on{{border-color:var(--blue);box-shadow:inset 3px 0 0 var(--blue)}}.scn:focus-visible,.jump a:focus-visible,summary:focus-visible{{outline:2px solid var(--blue);outline-offset:2px}}
.side-card{{background:#fff;border-radius:14px;padding:12px 14px;font-size:13px;color:#4A5160;line-height:1.6}}
aside ul{{margin:0;padding-left:18px;font-size:13px;color:#4A5160}}.grade{{list-style:none;padding:0}}
.sum{{font-size:13px;color:var(--soft)}}
main{{display:flex;flex-direction:column;height:100%;min-height:0}}
header{{flex:none;padding:18px 32px 12px;border-bottom:1px solid var(--line);display:flex;flex-wrap:wrap;gap:8px 20px;align-items:flex-end;justify-content:space-between}}
header h1{{margin:0;font-size:24px;font-weight:800;letter-spacing:-.03em;color:#14213D}}header p{{margin:2px 0 0;font-size:13px;color:var(--soft)}}
.jump{{display:flex;gap:6px}}.jump a{{font-size:13px;font-weight:600;color:var(--blue);text-decoration:none;border:1px solid var(--line);border-radius:30px;padding:4px 12px}}
.chat{{flex:0 1 auto;min-height:0;overflow-y:auto;padding:24px 32px 32px}}
.pane{{display:none}}.pane.on{{display:block}}
.inner{{max-width:920px;margin:0 auto;display:flex;flex-direction:column;gap:18px}}
.msg{{display:grid;grid-template-columns:34px minmax(0,1fr);gap:12px;align-items:start}}
.av{{width:34px;height:34px;border-radius:10px;display:grid;place-items:center;font-size:12px;font-weight:700;color:#fff}}
.av.u{{background:#24429A;font-size:9px}}.av.b{{background:#F07F1A}}
.msg.user{{grid-template-columns:minmax(0,1fr) 34px}}
.bubble{{justify-self:end;max-width:70%;background:var(--blue);color:#fff;border-radius:18px 18px 4px 18px;padding:10px 18px;align-self:center}}
.body{{display:flex;flex-direction:column;gap:10px}}
.plan{{background:var(--tint);border-radius:14px;padding:10px 16px;font-size:14px}}.plan b{{color:var(--blue);margin-right:8px}}
.pill{{display:inline-block;padding:2px 11px;border-radius:30px;font-size:12px;font-weight:700;margin-right:6px}}
.pill.gray{{background:#ECEEF2;color:#4A5160;font-weight:500}}.pill.ok{{background:#E3F5EA;color:#0A7A3E}}.pill.part{{background:#FFF1D6;color:#9A5B00}}.pill.info{{background:#E6EDFF;color:var(--blue)}}.pill.bad{{background:#FDE8E7;color:#B42318}}
.card{{border:1px solid var(--line);border-radius:14px;padding:16px 18px;font-size:14.5px}}
.card p{{margin:0 0 8px}}.card p:first-child{{font-size:15.5px}}.card ul{{margin:0 0 10px;padding-left:20px}}.card li{{margin:3px 0}}
.fu{{color:var(--blue);font-weight:500}}.ref{{color:var(--blue);font-size:12px;font-weight:600}}
.chips{{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}}
.chip{{background:var(--tint);color:#24429A;border:1px solid var(--line);border-radius:30px;padding:2px 11px;font-size:12px;white-space:nowrap}}
.chip.bad{{background:#FDE8E7;color:#B42318;border-color:#F5C2BE}}
.warn{{background:#FFF8E1;border-radius:10px;padding:8px 14px;font-size:13px;color:#7A4A00}}
.script{{border:2px solid var(--blue);background:#F5F8FF;border-radius:16px;padding:14px 18px}}
.st{{font-size:12.5px;font-weight:700;color:var(--blue);margin-bottom:4px}}.ss{{font-size:17px;line-height:1.7;color:#14213D;font-weight:500}}
.terms{{font-size:12.5px;color:var(--soft);margin-top:8px}}
.check{{align-self:flex-start;background:#FFF1D6;color:#7A4A00;border-radius:30px;padding:3px 13px;font-size:13px;font-weight:600}}
details{{border:1px solid var(--line);border-radius:12px;padding:8px 14px;font-size:13.5px}}summary{{cursor:pointer;color:var(--soft)}}
.ev{{padding:9px 0;border-bottom:1px solid #EEF1F6}}.ev:last-child{{border-bottom:none}}.quote{{color:var(--soft);font-size:12.5px;margin-top:3px}}
footer{{flex:none;padding:10px 32px 14px;border-top:1px solid var(--line);font-size:12.5px;color:var(--soft);text-align:center}}
@media(max-width:820px){{.app{{grid-template-columns:minmax(0,1fr);grid-template-rows:auto minmax(0,1fr)}}aside{{max-height:38vh}}header,.chat{{padding-left:16px;padding-right:16px}}.bubble{{max-width:85%}}}}
</style>
<div class="app">
<aside><h2>🦷 상담 시나리오</h2>{"".join(items)}<div id="side"></div></aside>
<main>
<header><div><h1>치아보험 약관 상담 도우미</h1><p>실제로 돌린 기록 · 8개 시나리오 × 3턴 · 답변 로직 v23 · Claude Haiku 5.5 · {E(sm.get("time", ""))}</p></div><nav class="jump" id="jump" aria-label="턴으로 이동"></nav></header>
<div class="chat" id="chat">{"".join(panes)}</div>
<footer>저장된 실행 기록을 보여 주는 화면입니다. 새 질문을 하려면 Streamlit 앱(app.py)을 실행하세요.</footer>
</main></div>
<script>
const chat=document.getElementById('chat');
function show(id){{
  document.querySelectorAll('.pane').forEach(p=>p.classList.toggle('on',p.id===id));
  document.querySelectorAll('.scn').forEach(b=>b.classList.toggle('on',b.dataset.s===id));
  const p=document.getElementById(id);
  document.getElementById('side').innerHTML=p.querySelector('template.side').innerHTML;
  document.getElementById('jump').innerHTML=p.querySelector('template.nav').innerHTML;
  document.querySelectorAll('#jump a').forEach(a=>a.onclick=e=>{{e.preventDefault();chat.scrollTop=document.querySelector(a.getAttribute('href')).offsetTop-12;}});
  const last=document.getElementById(p.dataset.last);requestAnimationFrame(()=>chat.scrollTop=last.offsetTop-12);
}}
document.querySelectorAll('.scn').forEach(b=>b.onclick=()=>show(b.dataset.s));
show('s0');
</script>
'''
out.write_text(page, encoding="utf-8")
print("ok", len(page))
