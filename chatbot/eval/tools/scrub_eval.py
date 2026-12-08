r"""v24 분석: 원인 지표(말하지 않은 계약 이름) + 결과 지표(채점)
실행 (chatbot 폴더에서): ..\..\..env\Scripts\python.exe eval	ools\scrub_eval.py v24a v24b
기준선(v23a·b·c, stream1·2) 결과 파일이 eval 폴더에 있어야 한다."""
import json, sys
from pathlib import Path
C = Path(__file__).resolve().parents[2]  # chatbot 폴더
sys.path.insert(0, str(C))
from src.turn import unsaid_names
sc = {s["id"]: s for s in json.load(open(C / "eval/scenarios.json", encoding="utf-8"))["scenarios"]}
def load(t): return json.load(open(C / f"eval/results_{t}.json", encoding="utf-8"))
def said(r): return " ".join(t["q"] for t in sc[r["scenario"]]["turns"][:r["turn"]])
def stats(tags, label):
    rows = [r for t in tags for r in load(t)["rows"] if "standalone" in r]
    n = len(rows)
    final = sum(bool(unsaid_names(r["standalone"], said(r))) for r in rows)
    raw = sum(any(l["names"] for l in (r.get("scrub") or [])) for r in rows) if rows and "scrub" in rows[0] else None
    allok = sum(r["status_ok"] and r["cite_ok"] and r["key_ok"] and r["ideal_ok"] for r in rows)
    s8 = [r for r in rows if r["scenario"].startswith("S8") and r["turn"] == 3]
    s5 = [r for r in rows if r["scenario"].startswith("S5")]
    print(f"{label}: 턴 {n} | 다시 쓴 질문에 말하지 않은 계약 이름 (최종) {final}/{n}"
          + (f" | 모델이 처음 쓴 것 {raw}/{n}" if raw is not None else "")
          + f" | 4개 다 통과 {allok}/{n} | S8 3턴 통과 {sum(r['ideal_ok'] and r['key_ok'] for r in s8)}/{len(s8)}"
          + f" | S5 통과 {sum(r['ideal_ok'] and r['key_ok'] and r['cite_ok'] for r in s5)}/{len(s5)}"
          + f" | 평균 {sum(r['sec'] for r in rows)/n:.1f}초")
    return rows
stats(["v23a", "v23b", "v23c", "stream1", "stream2"], "기준 (v23 로직, 오늘 5회)")
for t in sys.argv[1:]:
    rows = stats([t], t)
    for r in rows:
        if not (r["status_ok"] and r["cite_ok"] and r["key_ok"] and r["ideal_ok"]):
            print(f"   ✗ {r['scenario']} T{r['turn']} {r['status']} | {r['standalone']}")
