r"""v25 근거 이어 쓰기 비교: 통과 수, 이어 넣은 근거·2점·인용 수, 근거 판정 입력 토큰, 시간, 비용
실행 (chatbot 폴더에서): ..\..\..env\Scripts\python.exe eval	ools\carry_eval.py v24a v25a ...
(첫 인자로 결과 폴더를 줄 수도 있음. 생략하면 chatbot\eval)"""
import json, sys
from pathlib import Path

args = sys.argv[1:]
if args and Path(args[0]).is_dir():
    D, args = Path(args[0]), args[1:]
else:
    D = Path(__file__).resolve().parents[1]  # chatbot/eval
P = {"in": 0.10, "out": 0.50}  # $/MTok (Haiku 5.5)

def cost(u):
    return (u["input"] * P["in"] + u["output"] * P["out"] + u["cache_read"] * P["in"] * 0.1 + u["cache_write"] * P["in"] * 1.25) / 1e6

for tag in args:
    rows = json.load(open(D / f"results_{tag}.json", encoding="utf-8"))["rows"]
    allok = [r for r in rows if r["status_ok"] and r["cite_ok"] and r["key_ok"] and r["ideal_ok"]]
    byturn = {k: sum(1 for r in allok if r["turn"] == k) for k in (1, 2, 3)}
    car = [c for r in rows for c in (r.get("carried") or [])]
    car2 = [c for c in car if c["score"] == 2]
    cited = 0
    for r in rows:
        ids = {c["evidence_id"] for c in r["citations"]}
        cited += sum(1 for c in (r.get("carried") or []) if c["eid"] and c["eid"] in ids)
    jin = [u["input"] + u["cache_read"] for r in rows for u in r["usage"] if u["step"].startswith("5")]
    sec = sum(r["sec"] for r in rows if not (r["scenario"] == rows[0]["scenario"] and r["turn"] == 1)) / (len(rows) - 1)
    c = sum(cost(u) for r in rows for u in r["usage"]) / len(rows)
    print(f"{tag:<8} all {len(allok)}/{len(rows)} T1/T2/T3 {byturn[1]}/{byturn[2]}/{byturn[3]}  "
          f"carried {len(car)} →2점 {len(car2)} →인용 {cited}  judge입력 {sum(jin)/max(len(jin),1):.0f}tok  "
          f"평균 {sec:.1f}s(첫턴 제외)  ${c:.5f}/턴")
    for r in rows:
        if not (r["status_ok"] and r["cite_ok"] and r["key_ok"] and r["ideal_ok"]):
            f = "".join("O" if r[x] else "X" for x in ("status_ok", "cite_ok", "key_ok", "ideal_ok"))
            print(f"   실패 {r['scenario']} T{r['turn']} [{f}] carried={[(c['chunk_id'], c['score'], c['eid']) for c in (r.get('carried') or [])]}")
