"""
진단 점수 백테스트 (GitHub Actions 에서 실행)
1) 코스피·코스닥 전 종목 약 3년치 일봉 수집 (pykrx 날짜별 → 실패 시 FinanceDataReader 종목별)
2) 지표 계산 → 20거래일마다 '다음 20일 시장 대비 수익률'과의 순위상관(IC) 측정
3) 앞 기간(학습)으로 지표 비중 결정 → 뒤 1년(검증)에서 점수 5분위별 성과 확인
결과: backtest/result.json, backtest/REPORT.md
"""
import json, sys, time, datetime as dt
from pathlib import Path
import numpy as np, pandas as pd

OUT = Path(__file__).resolve().parent
START = (dt.date.today() - dt.timedelta(days=365 * 3 + 200)).strftime("%Y%m%d")
END = (dt.date.today() - dt.timedelta(days=1)).strftime("%Y%m%d")
TEST_FROM = (dt.date.today() - dt.timedelta(days=365)).strftime("%Y-%m-%d")
H = 20  # 앞으로 볼 기간(거래일)
log = []
def p(*a):
    s = " ".join(str(x) for x in a); print(s, flush=True); log.append(s)

# ---------------- 1. 데이터 ----------------
def load_pykrx():
    from pykrx import stock
    days = stock.get_previous_business_days(fromdate=START, todate=END)
    frames = []
    for i, d in enumerate(days):
        ds = d.strftime("%Y%m%d")
        for m in ("KOSPI", "KOSDAQ"):
            for t in range(3):
                try:
                    df = stock.get_market_ohlcv_by_ticker(ds, market=m); break
                except Exception as e:
                    time.sleep(2); df = None
            if df is None or df.empty: continue
            df = df.rename(columns={"시가": "o", "고가": "h", "저가": "l", "종가": "c", "거래량": "v"})[["o", "h", "l", "c", "v"]]
            df["date"] = pd.Timestamp(d); df["code"] = df.index; frames.append(df.reset_index(drop=True))
        if i % 50 == 0: p("pykrx", ds, len(frames))
    return pd.concat(frames)

def load_fdr():
    import FinanceDataReader as fdr
    from concurrent.futures import ThreadPoolExecutor
    lst = []
    for m in ("KOSPI", "KOSDAQ"):
        try:
            l = fdr.StockListing(m); lst.append(l)
        except Exception as e:
            p("listing 실패", m, e)
    L = pd.concat(lst)
    col = "Code" if "Code" in L.columns else "Symbol"
    codes = [c for c in L[col].astype(str) if c.isdigit() and len(c) == 6]
    p("FDR 종목 수", len(codes))
    s = pd.Timestamp(START).strftime("%Y-%m-%d")
    def get(c):
        for t in range(3):
            try:
                df = fdr.DataReader(c, s)
                if df is None or df.empty: return None
                df = df.rename(columns={"Open": "o", "High": "h", "Low": "l", "Close": "c", "Volume": "v"})[["o", "h", "l", "c", "v"]]
                df["date"] = df.index; df["code"] = c; return df.reset_index(drop=True)
            except Exception:
                time.sleep(1.5)
        return None
    with ThreadPoolExecutor(8) as ex:
        res = [r for r in ex.map(get, codes) if r is not None]
    return pd.concat(res)

def load():
    for name, fn in (("pykrx", load_pykrx), ("fdr", load_fdr)):
        try:
            df = fn()
            if df is not None and df["code"].nunique() > 1000 and df["date"].nunique() > 500:
                p("데이터 출처:", name, "종목", df["code"].nunique(), "일수", df["date"].nunique()); return df, name
            p(name, "데이터 부족", None if df is None else (df["code"].nunique(), df["date"].nunique()))
        except Exception as e:
            p(name, "실패:", repr(e)[:300])
    sys.exit("데이터 수집 실패")

# ---------------- 2. 지표 (update_data.py 와 같은 정의) ----------------
FEATS = ["rs60", "rs120", "d20", "d60", "ma2060", "d120", "rsi", "vola", "udv", "dd120", "rec60", "vtr"]
NAMES = {"rs60": "3개월 시장 대비 상대강도", "rs120": "6개월 시장 대비 상대강도", "d20": "20일선 이격도", "d60": "60일선 이격도",
         "ma2060": "20일선-60일선 간격(정배열 정도)", "d120": "120일선 이격도", "rsi": "RSI(14)", "vola": "20일 변동성",
         "udv": "오르는 날/내리는 날 거래량 비율", "dd120": "120일 고점 대비 하락률", "rec60": "60일 저점 대비 회복률", "vtr": "거래량 추세(5일/60일)"}

def features(g):
    c, v, h, l = g["c"], g["v"].astype(float), g["h"], g["l"]
    r = c.pct_change()
    f = pd.DataFrame(index=g.index)
    f["ret60"] = c / c.shift(60) - 1; f["ret120"] = c / c.shift(120) - 1
    m20, m60, m120 = c.rolling(20).mean(), c.rolling(60).mean(), c.rolling(120).mean()
    f["d20"] = c / m20 - 1; f["d60"] = c / m60 - 1; f["d120"] = c / m120 - 1; f["ma2060"] = m20 / m60 - 1
    up, dn = r.clip(lower=0), (-r).clip(lower=0)
    rs = up.ewm(alpha=1/14, adjust=False).mean() / dn.ewm(alpha=1/14, adjust=False).mean().replace(0, np.nan)
    f["rsi"] = 100 - 100 / (1 + rs)
    f["vola"] = r.rolling(20).std()
    uv = (v * (r > 0)).rolling(20).sum(); dv = (v * (r < 0)).rolling(20).sum()
    f["udv"] = np.log((uv + 1) / (dv + 1))
    f["dd120"] = c / h.rolling(120).max() - 1; f["rec60"] = c / l.rolling(60).min() - 1
    f["r20"] = c / c.shift(20) - 1
    f["vtr"] = np.log((v.rolling(5).mean() + 1) / (v.rolling(60).mean() + 1))
    f["fwd"] = c.shift(-H) / c - 1
    f["fmdd"] = l[::-1].rolling(H).min()[::-1].shift(-1) / c - 1  # 다음 20일 중 최저가 기준 하락폭
    f["liq"] = (c * v).rolling(20).mean()
    return f

def main():
    df, src = load()
    df = df[(df["c"] > 0)].sort_values(["code", "date"])
    df = df.groupby("code").filter(lambda g: len(g) > 200)
    F = df.groupby("code", group_keys=False).apply(lambda g: features(g.set_index("date"))).reset_index()
    F = F.rename(columns={"index": "date"}) if "date" not in F.columns else F
    F["code"] = df["code"].values
    # 시장(전 종목 중앙값) 대비
    for k, n in (("ret60", "rs60"), ("ret120", "rs120")):
        F[n] = F[k] - F.groupby("date")[k].transform("median")
    F["xr20"] = F["r20"] - F.groupby("date")["r20"].transform("median")
    F["xfwd"] = F["fwd"] - F.groupby("date")["fwd"].transform("median")
    F = F[F["liq"] > 5e8]  # 하루 거래대금 5억 미만 제외
    dates = sorted(F["date"].dropna().unique())
    reb = dates[130::H]
    S = F[F["date"].isin(reb)].dropna(subset=FEATS + ["xfwd"])
    p("표본", len(S), "리밸런싱 날짜", S["date"].nunique())
    train, test = S[S["date"] < TEST_FROM], S[S["date"] >= TEST_FROM]
    def ic(d, k, y="xfwd"):
        x = d.groupby("date").apply(lambda g: g[k].rank().corr(g[y].rank()))
        return x.mean(), x.mean() / (x.std() / np.sqrt(len(x))) if len(x) > 2 else 0
    res = {}
    for k in FEATS:
        a, t = ic(train, k); b, tb = ic(test, k); c2, _ = ic(train, k, "fmdd")
        res[k] = dict(name=NAMES[k], ic_train=round(a, 4), t_train=round(t, 2), ic_test=round(b, 4), t_test=round(tb, 2), ic_dd_train=round(c2, 4))
        p(f"{NAMES[k]:24s} 학습 IC {a:+.4f} (t {t:+.1f})  검증 IC {b:+.4f} (t {tb:+.1f})  하락폭 IC {c2:+.4f}")
    # 비중: 학습 t 절댓값 2 이상, IC 부호대로
    W = {k: res[k]["ic_train"] for k in FEATS if abs(res[k]["t_train"]) >= 2}
    tot = sum(abs(w) for w in W.values()) or 1
    W = {k: w / tot for k, w in W.items()}
    p("비중", W)
    def score(d):
        s = 0
        for k, w in W.items():
            s = s + w * (d.groupby("date")[k].rank(pct=True) - .5)
        return s
    out = {}
    for nm, d in (("train", train), ("test", test)):
        d = d.copy(); d["sc"] = score(d); d["pct"] = d.groupby("date")["sc"].rank(pct=True)
        d["grp"] = np.where(d["pct"] >= .7, "hold", np.where(d["pct"] <= .25, "cut", "watch"))
        g = d.groupby("grp").agg(n=("xfwd", "size"), xfwd=("xfwd", "mean"), win=("xfwd", lambda x: (x > 0).mean()),
                                 big_drop=("fmdd", lambda x: (x <= -.15).mean()), fwd=("fwd", "mean"))
        # 추세 안전장치: 60일선 아래+3개월 시장보다 10%p 약함 / 고점 대비 -20% / 20일 시장보다 10%p 약함 → 하나당 10점 감점(사이트 적용값)
        nf = ((d["d60"] < 0) & (d["rs60"] <= -.10)).astype(int) + (d["dd120"] <= -.20).astype(int) + (d["xr20"] <= -.10).astype(int)
        s100 = (d["pct"] * 100 - 20 * nf).clip(1, 99)
        d["grp2"] = np.where(s100 >= 70, "hold", np.where(s100 <= 25, "cut", "watch"))
        g2 = d.groupby("grp2").agg(n=("xfwd", "size"), xfwd=("xfwd", "mean"), win=("xfwd", lambda x: (x > 0).mean()),
                                   big_drop=("fmdd", lambda x: (x <= -.15).mean()), fwd=("fwd", "mean"))
        q = d.groupby(pd.qcut(d["pct"], 5, labels=False))["xfwd"].mean()
        out[nm + "_guard"] = dict(groups={k: {kk: round(float(vv), 4) for kk, vv in r.items()} for k, r in g2.iterrows()},
                                  ic=round(float(d.assign(s100=s100).groupby("date").apply(lambda g: g["s100"].rank().corr(g["xfwd"].rank())).mean()), 4))
        p(nm + "_guard", json.dumps(out[nm + "_guard"], ensure_ascii=False))
        for pen in (10, 15):
            s2 = (d["pct"] * 100 - pen * nf).clip(1, 99)
            gg = np.where(s2 >= 70, "hold", np.where(s2 <= 25, "cut", "watch"))
            g3 = d.assign(gg=gg).groupby("gg").agg(n=("xfwd", "size"), win=("xfwd", lambda x: (x > 0).mean()), big_drop=("fmdd", lambda x: (x <= -.15).mean()))
            out[f"{nm}_guard{pen}"] = {k: {kk: round(float(vv), 4) for kk, vv in r.items()} for k, r in g3.iterrows()}
            p(nm, pen, json.dumps(out[f"{nm}_guard{pen}"], ensure_ascii=False))
        out[nm] = dict(groups={k: {kk: round(float(vv), 4) for kk, vv in r.items()} for k, r in g.iterrows()},
                       quintile=[round(float(x), 4) for x in q.values],
                       ic=round(float(d.groupby("date").apply(lambda g: g["sc"].rank().corr(g["xfwd"].rank())).mean()), 4))
        p(nm, json.dumps(out[nm], ensure_ascii=False))
    R = dict(source=src, start=START, end=END, test_from=TEST_FROM, horizon=H, n=len(S), feats=res, weights=W, perf=out,
             note="현재 상장 종목만 사용(상장폐지 종목 제외)이라 결과가 다소 좋게 나올 수 있음")
    (OUT / "result.json").write_text(json.dumps(R, ensure_ascii=False, indent=1), "utf-8")
    (OUT / "REPORT.md").write_text("# 백테스트 로그\n\n```\n" + "\n".join(log) + "\n```\n", "utf-8")

if __name__ == "__main__":
    main()
