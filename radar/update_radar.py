"""
마켓레이더 (로봇 두 개의 탑) 데이터 만들기

- 탑 구성: radar/towers.json (최작가 채널이 공식 발표·기사·리포트로 직접 정리한 목록)
- 시세: 이 저장소 raw/ 폴더 = 금융위원회「주식시세정보」(공공데이터포털 data.go.kr)를
  update_data.py 가 매일 받아 둔 것. 다른 곳에서는 아무것도 가져오지 않습니다.
- 결과: radar/data/today.json (탑 화면), radar/data/stocks.json (종목 검색)

실행: python radar/update_radar.py   (인터넷 연결 필요 없음)
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "raw"
OUT = ROOT / "radar" / "data"
SPARK = 60


def chg(C, n):
    return round((C[-1] / C[-1 - n] - 1) * 100, 2) if len(C) > n and C[-1 - n] > 0 else None


def avg(xs):
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 2) if xs else None


def main():
    files = sorted(RAW.glob("*.json"))[-(SPARK + 25):]
    days = [(p.stem, json.loads(p.read_text("utf-8"))) for p in files]
    asof, latest = days[-1]
    towers = json.loads((ROOT / "radar" / "towers.json").read_text("utf-8"))

    def quote(code):
        rows = [day[code] for _, day in days if code in day]
        if len(rows) < 2 or code not in latest:
            return {}
        C = [r[3] for r in rows]
        V = [r[4] for r in rows]
        base = V[-21:-1] or V[:-1]
        return {"p": C[-1], "r1": chg(C, 1), "r5": chg(C, 5), "r20": chg(C, 20),
                "v": round(V[-1] / max(1, sum(base) / len(base)), 1), "sp": C[-SPARK:]}

    for tw in towers["towers"]:
        tops = [tw["top"]]
        for it in tops + [x for ly in tw["layers"] for x in ly["items"]]:
            if it.get("c"):
                it.update(quote(it["c"]))
        for ly in tw["layers"]:
            ly["avg"] = {k: avg([x.get(k) for x in ly["items"]]) for k in ("r1", "r5", "r20")}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "today.json").write_text(json.dumps({"asof": asof, **towers}, ensure_ascii=False, separators=(",", ":")), "utf-8")
    prev = days[-2][1]
    stocks = {c: [v[5], v[3], round((v[3] / prev[c][3] - 1) * 100, 2) if c in prev and prev[c][3] else None]
              for c, v in latest.items()}
    (OUT / "stocks.json").write_text(json.dumps(stocks, ensure_ascii=False, separators=(",", ":")), "utf-8")
    print("완료", asof, len(stocks), "종목")


if __name__ == "__main__":
    main()
