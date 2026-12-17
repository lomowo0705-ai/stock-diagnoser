"""
주식 진단기 데이터 갱신 스크립트 (하루 1번 실행)

- 공공데이터포털 '금융위원회_주식시세정보' API에서 코스피·코스닥 전 종목 일봉을 받아
  data/index.json (전 종목 판정 요약) 과 data/s/<종목코드>.json (차트용 일봉) 을 만듭니다.
- 처음 실행하면 최근 약 130거래일을 받아 raw/ 폴더에 저장하고, 이후에는 새 날짜만 추가로 받습니다.
- 인증키는 환경변수 DATA_GO_KR_KEY 에 '일반 인증키(Decoding)' 값을 넣습니다.
- 이 API는 기준일 다음 영업일 오후 1시 이후에 데이터가 올라옵니다.

실행: DATA_GO_KR_KEY=발급받은키 python update_data.py
"""
import json, os, sys, time, datetime as dt, urllib.parse, urllib.request, urllib.error
from pathlib import Path

KEY = os.environ.get("DATA_GO_KR_KEY", "").strip()
if "%" in KEY:  # Encoding 키를 넣어도 되도록 풀어서 사용
    KEY = urllib.parse.unquote(KEY)
print(f"[키 점검] 길이 {len(KEY)}, 끝 2자 형태 {'=' if KEY.endswith('=') else '기타'}, 공백 포함 {any(c.isspace() for c in KEY)}, 특수문자 {sorted(set(c for c in KEY if not c.isalnum()))}")
# 포털 안내상 최신 주소(V2). 안 되면 예전 주소로 자동 재시도합니다.
URLS = ["https://apis.data.go.kr/1160100/GetStockSecuritiesInfoService_V3/getStockPriceInfo_V3",
        "https://apis.data.go.kr/1160100/GetStockSecuritiesInfoService_V3/getStockPriceInfo",
        "https://apis.data.go.kr/1160100/GetStockSecuritiesInfoService_V2/getStockPriceInfo_V2",
        "https://apis.data.go.kr/1160100/service/GetStockSecuritiesInfoService/getStockPriceInfo"]
ROOT = Path(__file__).resolve().parent
RAW, OUT = ROOT / "raw", ROOT / "data"
KEEP_DAYS, CHART_DAYS = 140, 140
ROWS = [1000]


def fetch_day(basdt):
    """하루치 전 종목 시세. 휴장일이면 빈 dict."""
    rows, page = [], 1
    while True:
        body, errs = None, []
        for url in URLS:
            for nrows in (ROWS[0], 300):
                q = urllib.parse.urlencode({"serviceKey": KEY, "resultType": "json", "basDt": basdt,
                                            "numOfRows": nrows, "pageNo": page})
                for attempt in range(4):
                    time.sleep(0.4)
                    try:
                        with urllib.request.urlopen(url + "?" + q, timeout=60) as r:
                            txt = r.read().decode("utf-8", "replace")
                        try:
                            body = json.loads(txt)["response"]["body"]
                        except Exception:
                            errs.append(f"{'/'.join(url.split('/')[-2:])} rows={nrows}: 응답 형식 이상: {txt[:300]}")
                            break
                        ROWS[0] = nrows
                        break
                    except urllib.error.HTTPError as e:
                        errs.append(f"{'/'.join(url.split('/')[-2:])} rows={nrows}: HTTP {e.code} {e.read()[:300]!r}")
                        break
                    except Exception as e:
                        errs.append(f"{'/'.join(url.split('/')[-2:])} rows={nrows}: {e}")
                        time.sleep(20 * (attempt + 1))  # 연결이 막히면 잠깐 쉬었다가 다시
                if body is not None: break
            if body is not None: break
        if body is None:
            raise RuntimeError(f"{basdt} 요청 실패:\n" + "\n".join(errs))
        items = body.get("items") or {}
        items = items.get("item", []) if isinstance(items, dict) else []
        rows += items
        if len(rows) >= int(body.get("totalCount", 0)) or not items:
            break
        page += 1
    day = {}
    for it in rows:
        if it.get("mrktCtg") not in ("KOSPI", "KOSDAQ"):
            continue
        code = str(it["srtnCd"]).lstrip("A")
        try:
            o, h, l, c, v = (float(it[k]) for k in ("mkp", "hipr", "lopr", "clpr", "trqu"))
        except (KeyError, ValueError):
            continue
        if c <= 0:
            continue
        if o <= 0:  # 거래정지 등으로 시가가 0이면 종가로 채움
            o = h = l = c
        day[code] = [o, h, l, c, v, it["itmsNm"], it["mrktCtg"]]
    return day


def sync_raw():
    RAW.mkdir(exist_ok=True)
    have = sorted(p.stem for p in RAW.glob("*.json"))
    d = dt.date.today() - dt.timedelta(days=1)
    stop = dt.datetime.strptime(have[-1], "%Y%m%d").date() if have else None
    got = len(have)
    misses = 0
    while True:
        if stop and d <= stop:
            break
        if not stop and got >= KEEP_DAYS:
            break
        if d.weekday() < 5:
            s = d.strftime("%Y%m%d")
            day = fetch_day(s)
            if day:
                (RAW / f"{s}.json").write_text(json.dumps(day, ensure_ascii=False, separators=(",", ":")), "utf-8")
                got += 1
                misses = 0
                print("저장", s, len(day), "종목")
            else:
                misses += 1
                if not have and misses > 15:
                    break
        d -= dt.timedelta(days=1)
    # 중간에 끊겨서 과거 날짜가 모자라면 오래된 쪽으로 채움
    have = sorted(p.stem for p in RAW.glob("*.json"))
    if have and len(have) < KEEP_DAYS:
        d = dt.datetime.strptime(have[0], "%Y%m%d").date() - dt.timedelta(days=1)
        got, misses = len(have), 0
        while got < KEEP_DAYS and misses <= 15:
            if d.weekday() < 5:
                s = d.strftime("%Y%m%d")
                try:
                    day = fetch_day(s)
                except RuntimeError as e:
                    print("과거 채움 중단 (다음 실행 때 이어서):", str(e)[:300])
                    break
                if day:
                    (RAW / f"{s}.json").write_text(json.dumps(day, ensure_ascii=False, separators=(",", ":")), "utf-8")
                    got += 1; misses = 0
                    print("과거 채움", s, len(day), "종목")
                else:
                    misses += 1
            d -= dt.timedelta(days=1)
    for p in sorted(RAW.glob("*.json"))[:-KEEP_DAYS]:
        p.unlink()


def sma(a, n, i):
    if i < n - 1:
        return None
    return sum(a[i - n + 1:i + 1]) / n


# 백테스트(backtest/result.json)로 정한 지표 비중. 음수 = 값이 클수록 위험
W = json.loads((ROOT / "backtest" / "result.json").read_text("utf-8"))["weights"] if (ROOT / "backtest" / "result.json").exists() else {}


def feats(bars):
    """backtest/bt.py 의 features() 와 같은 정의 (마지막 날 값)"""
    C = [b[4] for b in bars]; Hh = [b[2] for b in bars]; Ll = [b[3] for b in bars]; V = [float(b[5]) for b in bars]
    L = len(C) - 1
    if L < 121:
        return None
    r = [0.0] + [C[i] / C[i - 1] - 1 for i in range(1, L + 1)]
    m20, m60, m120 = sma(C, 20, L), sma(C, 60, L), sma(C, 120, L)
    a = 1 / 14; ag = al = 0.0
    for i in range(1, L + 1):
        ag = ag + a * (max(r[i], 0) - ag) if i > 1 else max(r[i], 0)
        al = al + a * (max(-r[i], 0) - al) if i > 1 else max(-r[i], 0)
    rsi = 100 - 100 / (1 + ag / al) if al > 0 else 100
    rr = r[L - 19:L + 1]; mu = sum(rr) / 20
    vola = (sum((x - mu) ** 2 for x in rr) / 19) ** .5
    uv = sum(V[i] for i in range(L - 19, L + 1) if r[i] > 0); dv = sum(V[i] for i in range(L - 19, L + 1) if r[i] < 0)
    import math
    return dict(ret60=C[L] / C[L - 60] - 1, d20=C[L] / m20 - 1, d60=C[L] / m60 - 1, d120=C[L] / m120 - 1, ma2060=m20 / m60 - 1,
                rsi=rsi, vola=vola, udv=math.log((uv + 1) / (dv + 1)), dd120=C[L] / max(Hh[L - 119:L + 1]) - 1,
                rec60=C[L] / min(Ll[L - 59:L + 1]) - 1, r20=C[L] / C[L - 20] - 1, m20=m20, m60=m60, c=C[L],
                chg=C[L] / C[L - 1] - 1)


def score_all(F):
    """F: {code: feats}. 그날 전 종목 안에서 순위(0~1)로 바꿔 비중을 곱해 더함 → 점수 백분위"""
    codes = list(F)
    med = sorted(F[c]["ret60"] for c in codes)[len(codes) // 2]
    for c in codes:
        F[c]["rs60"] = F[c]["ret60"] - med
    pr = {}
    for k in W:
        order = sorted(codes, key=lambda c: F[c][k])
        n = len(order)
        for i, c in enumerate(order):
            pr.setdefault(c, {})[k] = (i + 1) / n
    sc = {c: sum(W[k] * (pr[c][k] - .5) for k in W) for c in codes}
    order = sorted(codes, key=lambda c: sc[c])
    pct = {c: (i + 1) / len(order) for i, c in enumerate(order)}
    return pct, pr


def guard(f, mk20):
    """추세 안전장치: 점수가 높아도 이미 크게 꺾인 종목은 하나당 10점 감점 (백테스트에서 10점이 가장 균형적) (backtest/bt.py 와 같은 기준)"""
    g = []
    if f["d60"] < 0 and f["rs60"] <= -.10:
        g.append("trend")   # 60일선 아래 + 3개월 시장보다 10%p 이상 약함
    if f["dd120"] <= -.20:
        g.append("dd")      # 120일 고점 대비 -20% 이하
    if f["r20"] - mk20 <= -.10:
        g.append("weak")    # 최근 20일 시장보다 10%p 이상 약함
    return g


def build():
    files = sorted(RAW.glob("*.json"))
    if not files:
        sys.exit("raw 데이터가 없습니다")
    days = [(p.stem, json.loads(p.read_text("utf-8"))) for p in files]
    latest_date, latest = days[-1]
    (OUT / "s").mkdir(parents=True, exist_ok=True)
    for p in (OUT / "s").glob("*.json"):
        p.unlink()
    allbars, F = {}, {}
    for code in latest:
        bars = [[d, *day[code][:5]] for d, day in days if code in day][-CHART_DAYS:]
        f = feats(bars)
        if f:
            allbars[code], F[code] = bars, f
    pct, pr = score_all(F)
    r20s = sorted(F[c]["r20"] for c in F)
    mk20 = r20s[len(r20s) // 2] * 100 if r20s else 0.0
    items = []
    for code, (_, _, _, _, _, name, mkt) in latest.items():
        if code not in F:
            continue
        f, bars = F[code], allbars[code]
        g = guard(f, mk20 / 100)
        s100 = max(1, min(99, round(pct[code] * 100 - 10 * len(g))))
        v = 0 if s100 >= 70 else 2 if s100 <= 25 else 1
        (OUT / "s" / f"{code}.json").write_text(
            json.dumps([[b[0], b[1], b[2], b[3], b[4], int(b[5])] for b in bars], separators=(",", ":")), "utf-8")
        items.append({"c": code, "n": name, "m": mkt, "p": f["c"], "r": round(f["chg"] * 100, 2), "v": v,
                      "sc": round(pct[code], 3), "s": s100, "g": g, "rel": round(f["r20"] * 100 - mk20, 1),
                      "k": {k: round(pr[code][k], 3) for k in W},
                      "x": {k: round(f[k], 4) for k in ("ma2060", "d120", "rs60", "ret60", "d60", "rsi", "vola", "dd120", "rec60", "udv", "r20")}})
    (OUT / "index.json").write_text(json.dumps({"asof": latest_date, "mk20": round(mk20, 2), "items": items}, ensure_ascii=False,
                                               separators=(",", ":")), "utf-8")
    print(f"완료: {latest_date} 기준 {len(items)}종목")


if __name__ == "__main__":
    if not KEY:
        sys.exit("DATA_GO_KR_KEY 환경변수에 인증키를 넣어주세요")
    sync_raw()
    build()
