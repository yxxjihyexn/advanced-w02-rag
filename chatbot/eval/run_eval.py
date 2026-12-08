r"""멀티턴 평가: 시나리오 8개 x 3턴을 실제 챗봇 단계(turn.run_turn)로 돌리고 자동 채점.

실행 (2주차 폴더에서): ..\..\venv\Scripts\python.exe chatbot\eval\run_eval.py v1 "메모"
출력: chatbot/eval/results_v1.json (턴별 전체 기록) + 화면 요약
Haiku 호출: 턴당 약 3번 → 24턴이면 약 75번

자동 채점 항목 (턴마다)
 - status_ok : 답변 상태가 기대한 것 중 하나인가 (답변/되묻기/범위밖 등)
 - cite_ok   : 인용이 필요한 턴에서, 원문 확인을 통과한 인용이 1개 이상인가
 - key_ok    : 약관에서 확인한 핵심어가 답변 또는 인용에 들어 있는가
 - ideal_ok  : (엄격) 질문만 보고 정한 '이상적인 답변상태'와 같은가 — 답할 수 있는데 되묻기로 미루는 과잉 신중을 잡는다
 - sec       : 걸린 시간
"""
import json
import statistics
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from src import search_tool, turn  # noqa: E402


def score(t: dict, r: dict) -> dict:
    out = r["out"]
    blob = out["answer"] + " " + " ".join(c["quote"] for c in r["citations"])
    nospace = blob.replace(" ", "")
    verified = sum(c["verified"] for c in r["citations"])
    return {"status_ok": out["answer_status"] in t["status"],
            "ideal_ok": out["answer_status"] in t.get("ideal", t["status"]),
            "cite_ok": (verified > 0) if t["cite"] else True,
            "key_ok": (not t["keys"]) or any(k.replace(" ", "") in nospace for k in t["keys"]),
            "n_cite": len(r["citations"]), "n_verified": verified}


def main():
    tag = sys.argv[1] if len(sys.argv) > 1 else "v1"
    note = sys.argv[2] if len(sys.argv) > 2 else ""
    only = sys.argv[3] if len(sys.argv) > 3 else ""          # 예: S5 → 그 시나리오만 (드문 오류 집중 측정용)
    repeat = int(sys.argv[4]) if len(sys.argv) > 4 else 1   # 예: 10 → 같은 시나리오를 10번 반복
    sc = json.loads((HERE / "scenarios.json").read_text(encoding="utf-8"))["scenarios"]
    search_tool.pipe()
    rows = []
    sc = [s for s in sc if s["id"].startswith(only)] * repeat
    for s in sc:
        state, hist = turn.new_state(s["customer"]), []
        for k, t in enumerate(s["turns"], 1):
            try:
                r = turn.run_turn(t["q"], state, hist)
            except Exception as e:  # noqa: BLE001
                print(f"{s['id']} T{k} 오류: {type(e).__name__}: {e}")
                rows.append({"scenario": s["id"], "turn": k, "q": t["q"], "error": str(e),
                             "status_ok": False, "cite_ok": False, "key_ok": False, "ideal_ok": False, "sec": 0})
                continue
            hist.append({"question": t["q"], "answer": r["out"]["answer"]})
            m = score(t, r)
            rows.append({"scenario": s["id"], "turn": k, "q": t["q"], **m, "sec": r["total_sec"],
                         "status": r["out"]["answer_status"], "standalone": r["standalone_question"],
                         "intent": r["intent"], "tools": [x["name"] for x in r["tools"]], "search_args": [x["args"] for x in r["tools"] if x["name"] == "search_policy"], "scrub": r.get("scrub"), "carried": r.get("carried"),
                         "judged": [(h["page"], h["score"]) for h in r["judged"]],
                         "answer": r["out"]["answer"], "follow_up": r["out"]["follow_up_question"],
                         "citations": [{k_: c[k_] for k_ in ("evidence_id", "contract", "article", "page", "quote", "verified")} for c in r["citations"]],
                         "pct_mix": [w for w in r["warnings"] if w.startswith("지급률과")], "warnings": r["warnings"], "usage": r["usage"], "script": r.get("script"), "benefit_rows": r.get("benefit_rows"), "supplemented": r.get("supplemented"), "progress": r.get("progress"), "out_full": r["out"]})
            flag = "".join("O" if m[x] else "X" for x in ("status_ok", "cite_ok", "key_ok", "ideal_ok"))
            print(f"{s['id']:<18} T{k} [{flag}] {r['out']['answer_status']:<12} {r['total_sec']:>5}s  {t['q']}", flush=True)
        rows[-1]["final_state"] = {k: v for k, v in state.items() if k != "customer"}
    ok = [x for x in rows if "error" not in x]
    secs = [x["sec"] for x in ok]
    cache = [u["cache_read"] for x in ok for u in x["usage"]]
    summary = {"tag": tag, "note": note, "turns": len(rows), "errors": len(rows) - len(ok),
               "status_ok": sum(x["status_ok"] for x in rows), "cite_ok": sum(x["cite_ok"] for x in rows),
               "key_ok": sum(x["key_ok"] for x in rows), "ideal_ok": sum(x.get("ideal_ok", False) for x in rows),
               "all_ok": sum(x["status_ok"] and x["cite_ok"] and x["key_ok"] for x in rows),
               "sec_mean": round(statistics.mean(secs), 1) if secs else 0,
               "sec_median": round(statistics.median(secs), 1) if secs else 0,
               "calls": sum(len(x["usage"]) for x in ok),
               "cache_hit_calls": sum(c > 0 for c in cache),
               "time": time.strftime("%Y-%m-%d %H:%M")}
    (HERE / f"results_{tag}.json").write_text(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    print("\n요약:", json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
