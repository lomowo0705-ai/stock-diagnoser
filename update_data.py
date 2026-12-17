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
URLS = ["https://apis.data.go.kr/1160100/GetStockSecuritiesInfoService_V2/getStockPriceInfo_V2",
        "https://apis.data.go.kr/1160100/service/GetStockSecuritiesInfoService/getStockPriceInfo"]
ROOT = Path(__file__).resolve().parent
RAW, OUT = ROOT / "raw", ROOT / "data"
KEEP_DAYS, CHART_DAYS = 130, 130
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
                for attempt in range(2):
                    try:
                        with urllib.request.urlopen(url + "?" + q, timeout=150) as r:
                            txt = r.read().decode("utf-8", "replace")
                        try:
                            body = json.loads(txt)["response"]["body"]
                        except Exception:
                            errs.append(f"{url.split('/')[-2]} rows={nrows}: 응답 형식 이상: {txt[:300]}")
                            break
                        ROWS[0] = nrows
                        break
                    except urllib.error.HTTPError as e:
                        errs.append(f"{url.split('/')[-2]} rows={nrows}: HTTP {e.code} {e.read()[:300]!r}")
                        break
                    except Exception as e:
                        errs.append(f"{url.split('/')[-2]} rows={nrows}: {e}")
                        time.sleep(3)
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
    for p in sorted(RAW.glob("*.json"))[:-KEEP_DAYS]:
        p.unlink()


def sma(a, n, i):
    if i < n - 1:
        return None
    return sum(a[i - n + 1:i + 1]) / n


def judge(bars, mk=0.0):
    """index.html 의 judge() 와 같은 규칙"""
    C = [b[4] for b in bars]; Hi = [b[2] for b in bars]; V = [b[5] for b in bars]; L = len(C) - 1
    if L < 65:
        return None
    c, m20, m60, m20p = C[L], sma(C, 20, L), sma(C, 60, L), sma(C, 20, L - 5)
    v5, v20 = sma(V, 5, L), sma(V, 20, L)
    vr = v5 / v20 if v20 else 1
    gc = None
    for i in range(L, L - 30, -1):
        if sma(C, 20, i) > sma(C, 60, i) and sma(C, 20, i - 1) <= sma(C, 60, i - 1):
            gc = L - i
            break
    up, arr, slope, c60 = c >= m20, m20 > m60, m20 > m20p, c >= m60
    r20 = (c / C[L - 20] - 1) * 100
    rel = r20 - mk
    v = 0 if (up and arr and slope) else 2 if ((not up) and (not slope) and ((not arr) or (not c60))) else 1
    fault = "종목" if rel <= -5 else "시장" if mk <= -3 else "둘다"
    gap = (c / m20 - 1) * 100
    pull = gc is not None and gc <= 25 and -2 <= gap <= 4
    return dict(v=v, vr=round(vr, 2), gc=gc, gap=round(gap, 2), pull=pull, rel=round(rel, 1), f=fault,
                c=c, chg=round((c / C[L - 1] - 1) * 100, 2))


def build():
    files = sorted(RAW.glob("*.json"))
    if not files:
        sys.exit("raw 데이터가 없습니다")
    days = [(p.stem, json.loads(p.read_text("utf-8"))) for p in files]
    latest_date, latest = days[-1]
    (OUT / "s").mkdir(parents=True, exist_ok=True)
    for p in (OUT / "s").glob("*.json"):
        p.unlink()
    allbars = {}
    r20s = []
    for code in latest:
        bars = [[d, *day[code][:5]] for d, day in days if code in day][-CHART_DAYS:]
        allbars[code] = bars
        if len(bars) > 66:
            r20s.append((bars[-1][4] / bars[-21][4] - 1) * 100)
    r20s.sort()
    mk20 = r20s[len(r20s) // 2] if r20s else 0.0
    items = []
    for code, (_, _, _, _, _, name, mkt) in latest.items():
        bars = allbars[code]
        j = judge(bars, mk20)
        if not j:
            continue
        (OUT / "s" / f"{code}.json").write_text(
            json.dumps([[b[0], b[1], b[2], b[3], b[4], int(b[5])] for b in bars], separators=(",", ":")), "utf-8")
        items.append({"c": code, "n": name, "m": mkt, "p": j["c"], "r": j["chg"], "v": j["v"],
                      "vr": j["vr"], "gc": j["gc"], "gap": j["gap"], "pull": j["pull"], "rel": j["rel"], "f": j["f"]})
    (OUT / "index.json").write_text(json.dumps({"asof": latest_date, "mk20": round(mk20, 2), "items": items}, ensure_ascii=False,
                                               separators=(",", ":")), "utf-8")
    print(f"완료: {latest_date} 기준 {len(items)}종목")


if __name__ == "__main__":
    if not KEY:
        sys.exit("DATA_GO_KR_KEY 환경변수에 인증키를 넣어주세요")
    sync_raw()
    build()
