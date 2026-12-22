"""
마켓레이더 데이터 갱신 (평일 장 마감 후 1번)

- 네이버 증권 테마 데이터로 오늘 뜨거운 테마 순위, 테마별 대장 종목, 오른 이유(뉴스 제목)를 만듭니다.
- 급등주 검색기: 뜨거운 테마 안의 종목만 대상으로
    · 눌림목: 단기선이 장기선을 골든크로스한 뒤 전 고점을 살짝 넘기고, 거래량이 줄며 단기선 쪽으로 처음 눌린 종목
    · 장대양봉: 거래량이 크게 붙은 장대양봉 (골든크로스 직전·직후 종목 우선)
- 저장소의 raw/ (전 종목 140거래일 시세)로 같은 규칙을 과거에 돌린 '과거 검증' 기록과,
  매일 잡힌 종목을 그대로 쌓는 '실시간' 기록을 함께 만듭니다. 손실 난 종목도 전부 남깁니다.

실행: python radar/update_radar.py            (오늘 데이터 + 기록 갱신)
      python radar/update_radar.py --backtest (과거 검증만 다시 계산)
"""
import json, sys, time, re, html, datetime as dt, urllib.request, urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "raw"
OUT = ROOT / "radar" / "data"
LIVE = OUT / "live"
UA = {"User-Agent": "Mozilla/5.0 (radar-bot)", "Referer": "https://m.stock.naver.com/"}

# ── 규칙 숫자 (화면·과거 검증·실시간 모두 같은 값) ─────────────────────────
S, L = 15, 70              # 계산용 단기선/장기선 (화면 설명은 20일선/60일선)
GC_WITHIN = 30             # 골든크로스 후 며칠 안의 첫 눌림까지
PULL_LO, PULL_HI = -0.05, 0.06   # 단기선 대비 종가 위치
MIN_CAP = 800e8            # 시가총액 800억 이상
HOT_N = 15                 # 뜨거운 테마 상위 몇 개 안에서만 찾을지
JUMP_MIN = 0.10            # 장대양봉: 하루 +10% 이상
JUMP_BODY = 0.07           # 몸통(시가→종가) 7% 이상
JUMP_VOL = 3.0             # 거래량이 직전 20일 평균의 3배 이상
FEE = 0.0025               # 왕복 비용(세금+수수료) 0.25%
EXIT = {   # 신호 다음 날 시가에 사서, 아래 중 먼저 닿는 것으로 정리
    "jump": {"tp": 0.05, "sl": -0.10, "days": 5, "label": "다음 날 시가 매수 → +5% 익절 / -10% 손절 / 아니면 5거래일째 종가 정리"},
    "pull": {"tp": 0.15, "sl": -0.07, "days": 10, "label": "다음 날 시가 매수 → +15% 익절 / -7% 손절 / 아니면 10거래일째 종가 정리"},
}
PEAK_DAYS, PEAK_HIT = 3, 0.05   # '포착 후 3거래일 안 장중 최고가가 포착가 대비 +5% 이상' 비율


def get(url, tries=4):
    for a in range(tries):
        try:
            time.sleep(0.08)
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except Exception as e:
            if a == tries - 1:
                print("요청 실패", url, e)
                return None
            time.sleep(2 * (a + 1))


def num(x):
    try:
        return float(str(x).replace(",", ""))
    except Exception:
        return 0.0


# ── 네이버 테마 ───────────────────────────────────────────────────────────
def fetch_themes():
    groups, page = [], 1
    while True:
        d = get(f"https://m.stock.naver.com/api/stocks/theme?page={page}&pageSize=100")
        if not d:
            break
        groups += d["groups"]
        if len(groups) >= d["totalCount"] or not d["groups"]:
            break
        page += 1
    themes = []
    for g in groups:
        d = get(f"https://m.stock.naver.com/api/stocks/theme/{g['no']}?page=1&pageSize=100")
        if not d:
            continue
        info = d.get("themeItemInfoMap") or {}
        mem = []
        for s in d["stocks"]:
            if s.get("stockEndType") != "stock":
                continue
            mem.append({"c": s["itemCode"], "n": s["stockName"], "p": num(s["closePriceRaw"]),
                        "r": num(s["fluctuationsRatio"]) * (-1 if s["compareToPreviousPrice"]["code"] in ("4", "5") else 1),
                        "tv": num(s["accumulatedTradingValueRaw"]), "cap": num(s["marketValueRaw"]),
                        "why": (info.get(s["itemCode"]) or "")[:160]})
        themes.append({"no": g["no"], "name": g["name"], "chg": num(g["changeRate"]), "up": g["riseCount"],
                       "dn": g["fallCount"], "tot": g["totalCount"], "desc": (d.get("themeDescription") or "")[:200],
                       "mem": mem})
    print("테마", len(themes))
    return themes


def pct_rank(vals):
    order = sorted(range(len(vals)), key=lambda i: vals[i])
    r = [0.0] * len(vals)
    for k, i in enumerate(order):
        r[i] = (k + 1) / len(vals)
    return r


def hot_rank(rows):
    """rows: [{chg, up, tot, tv}] → 점수(0~1). 등락률 50%, 상승 종목 비율 25%, 거래대금 25%"""
    a = pct_rank([x["chg"] for x in rows])
    b = pct_rank([x["up"] / max(1, x["tot"]) for x in rows])
    c = pct_rank([x["tv"] for x in rows])
    return [.5 * a[i] + .25 * b[i] + .25 * c[i] for i in range(len(rows))]


# ── 시세 ─────────────────────────────────────────────────────────────────
def load_raw():
    days = []
    for p in sorted(RAW.glob("*.json")):
        days.append((p.stem, json.loads(p.read_text("utf-8"))))
    return days


def bars_from_raw(days, code):
    return [(d, *day[code][:5]) for d, day in days if code in day]


def naver_recent(code, n=10):
    d = get(f"https://m.stock.naver.com/api/stock/{code}/price?pageSize={n}&page=1") or []
    out = []
    for x in d:
        out.append((x["localTradedAt"].replace("-", "")[:8], num(x["openPrice"]), num(x["highPrice"]), num(x["lowPrice"]),
                    num(x["closePrice"]), num(x["accumulatedTradingVolume"])))
    return sorted(out)


def naver_bars(code, pages=3):
    out = []
    for pg in range(1, pages + 1):
        d = get(f"https://m.stock.naver.com/api/stock/{code}/price?pageSize=60&page={pg}") or []
        for x in d:
            out.append((x["localTradedAt"].replace("-", "")[:8], num(x["openPrice"]), num(x["highPrice"]), num(x["lowPrice"]),
                        num(x["closePrice"]), num(x["accumulatedTradingVolume"])))
        if len(d) < 60:
            break
    return sorted(set(out))


def eps_ok(code, cache={}):
    if code not in cache:
        d = get(f"https://m.stock.naver.com/api/stock/{code}/integration") or {}
        eps = None
        for t in d.get("totalInfos", []):
            if t.get("code") == "eps":
                eps = num(re.sub(r"[^0-9.\-]", "", t.get("value", "")) or 0)
        cache[code] = eps
    return cache[code] is None or cache[code] > 0


# ── 신호 ─────────────────────────────────────────────────────────────────
def ma(C, n, i):
    return sum(C[i - n + 1:i + 1]) / n if i >= n - 1 else None


def signal(bars, i):
    """bars[i] 날 장 마감 기준 신호. ('pull'|'jump', 설명 dict) 또는 None"""
    if i < L + 2:
        return None
    O = [b[1] for b in bars]; H = [b[2] for b in bars]; C = [b[4] for b in bars]; V = [b[5] for b in bars]
    s, l = ma(C, S, i), ma(C, L, i)
    chg = C[i] / C[i - 1] - 1
    avgv = sum(V[i - 20:i]) / 20 or 1
    # 장대양봉
    if chg >= JUMP_MIN and (C[i] - O[i]) / O[i] >= JUMP_BODY and V[i] >= JUMP_VOL * avgv:
        gap = (l - s) / l
        return "jump", {"chg": chg, "limit": chg >= 0.295, "vx": V[i] / avgv, "gc": "직후" if s > l else ("임박" if gap < .03 else "")}
    # 골든크로스 후 첫 눌림
    if s <= l or C[i] < l:
        return None
    g = None
    for k in range(i, max(L, i - GC_WITHIN), -1):
        if ma(C, S, k) > ma(C, L, k) and ma(C, S, k - 1) <= ma(C, L, k - 1):
            g = k
            break
    if g is None or g >= i - 1:
        return None
    pos = C[i] / s - 1
    if not (PULL_LO <= pos <= PULL_HI):
        return None
    peak_i = max(range(g, i), key=lambda k: H[k])
    prev_hi = max(H[max(0, g - 60):g])
    if H[peak_i] < prev_hi * 0.995:       # 전 고점 근처까지 슈팅이 있었는지
        return None
    if C[i] > H[peak_i] * 0.97 or peak_i > i - 2:   # 고점에서 실제로 눌렸는지
        return None
    v3 = sum(V[i - 2:i + 1]) / 3
    vpk = max(V[g:i])
    if v3 > vpk * 0.6:                    # 눌릴 때 거래량이 말랐는지
        return None
    # 첫 눌림만: GC 이후 이 조건을 이미 만족한 날이 있으면 제외
    for k in range(g + 2, i):
        sk = ma(C, S, k)
        if PULL_LO <= C[k] / sk - 1 <= PULL_HI and C[k] <= H[peak_i] * 0.97 and max(range(g, k), key=lambda j: H[j]) <= k - 2 \
                and sum(V[k - 2:k + 1]) / 3 <= max(V[g:k]) * 0.6 and max(H[g:k]) >= prev_hi * 0.995:
            return None
    return "pull", {"pos": pos, "gc_days": i - g, "vdry": v3 / vpk, "drop": C[i] / H[peak_i] - 1}


def simulate(bars, i, kind):
    """신호 다음 날 시가 매수 → 규칙대로 정리. peak = 포착가(신호 날 종가) 대비 3거래일 안 장중 최고가"""
    r = EXIT[kind]
    out = {"peak": round(max(x[2] for x in bars[i + 1:i + 1 + PEAK_DAYS]) / bars[i][4] - 1, 4) if i + 1 < len(bars) else None}
    if i + 1 >= len(bars):
        return {**out, "status": "대기", "entry": None}
    e = bars[i + 1][1]
    tp, sl = e * (1 + r["tp"]), e * (1 + r["sl"])
    for k in range(i + 1, min(len(bars), i + 1 + r["days"])):
        _, o, h, lo, c, _ = bars[k]
        first = k == i + 1
        if lo <= sl:   # 같은 날 둘 다 닿으면 손절로 (보수적). 갭 하락이면 시가로
            px = sl if first else min(o, sl)
            return {**out, "status": "손절", "entry": e, "exit": px, "exitd": bars[k][0], "ret": px / e - 1 - FEE, "held": k - i}
        if h >= tp:
            px = tp if first else max(o, tp)
            return {**out, "status": "익절", "entry": e, "exit": px, "exitd": bars[k][0], "ret": px / e - 1 - FEE, "held": k - i}
    k = i + r["days"]
    if k < len(bars):
        c = bars[k][4]
        return {**out, "status": "수익 정리" if c / e - 1 - FEE > 0 else "손실 정리", "entry": e, "exit": c, "exitd": bars[k][0],
                "ret": c / e - 1 - FEE, "held": r["days"]}
    c = bars[-1][4]
    return {**out, "status": "진행중", "entry": e, "exit": c, "exitd": bars[-1][0], "ret": c / e - 1 - FEE, "held": len(bars) - 1 - i}


def summarize(trades):
    out = {}
    for kind in ("jump", "pull", "all"):
        t = [x for x in trades if (kind == "all" or x["k"] == kind) and x["status"] not in ("진행중", "대기")]
        if not t:
            out[kind] = {"n": 0}
            continue
        rets = [x["ret"] for x in t]
        srt = sorted(rets)
        out[kind] = {"n": len(t), "win": sum(r > 0 for r in rets) / len(t), "avg": sum(rets) / len(t),
                     "med": srt[len(srt) // 2], "best": max(rets), "worst": min(rets),
                     "up": sum(r > 0 for r in rets), "dn": sum(r <= 0 for r in rets),
                     "tp": sum(x["status"] == "익절" for x in t), "sl": sum(x["status"] == "손절" for x in t),
                     "hit": sum((x.get("peak") or 0) >= PEAK_HIT for x in t) / len(t),
                     "peak_med": sorted(x.get("peak") or 0 for x in t)[len(t) // 2]}
    return out


# ── 과거 검증 ─────────────────────────────────────────────────────────────
def backtest(themes, days):
    """raw 전 종목 시세 + 현재 테마 구성으로, 그날그날 뜨거운 테마를 다시 계산해서 신호를 찾는다."""
    caps = {m["c"]: m["cap"] for t in themes for m in t["mem"]}
    names = {m["c"]: m["n"] for t in themes for m in t["mem"]}
    tm = [(t["name"], [m["c"] for m in t["mem"]]) for t in themes if len(t["mem"]) >= 4]
    dates = [d for d, _ in days]
    allc = {c for _, cs in tm for c in cs}
    B = {c: bars_from_raw(days, c) for c in allc}
    B = {c: b for c, b in B.items() if len(b) > L + 5}
    idx = {c: {b[0]: k for k, b in enumerate(bars)} for c, bars in B.items()}
    trades = []
    for di in range(L + 3, len(dates)):
        d, prev = dates[di], dates[di - 1]
        day, pday = days[di][1], days[di - 1][1]
        rows = []
        for name, cs in tm:
            ch, up, tv, n = 0, 0, 0, 0
            for c in cs:
                if c in day and c in pday and pday[c][3] > 0:
                    r = day[c][3] / pday[c][3] - 1
                    ch += r; up += r > 0; tv += day[c][3] * day[c][4]; n += 1
            if n >= 4:
                rows.append({"name": name, "cs": cs, "chg": ch / n * 100, "up": up, "tot": n, "tv": tv})
        sc = hot_rank(rows)
        hot = sorted(range(len(rows)), key=lambda i: -sc[i])[:HOT_N]
        seen = set()
        for hi in hot:
            for c in rows[hi]["cs"]:
                if c in seen or c not in B or d not in idx[c] or caps.get(c, 0) < MIN_CAP:
                    continue
                seen.add(c)
                i = idx[c][d]
                sg = signal(B[c], i)
                if not sg:
                    continue
                kind, info = sg
                if kind == "pull" and not eps_ok(c):
                    continue
                res = simulate(B[c], i, kind)
                if res["status"] == "대기":   # 마지막 날 신호는 실시간 기록에서 이어서 추적
                    continue
                trades.append({"d": d, "k": kind, "c": c, "n": names.get(c, c), "th": rows[hi]["name"],
                               "sig": B[c][i][4], **res})
    for t in trades:
        for k in ("entry", "exit", "ret", "sig", "peak"):
            if t.get(k) is not None:
                t[k] = round(t[k], 4 if k in ("ret", "peak") else 0)
    first = dates[L + 3] if len(dates) > L + 3 else ""
    res = {"from": first, "to": dates[-1], "days": len(dates) - L - 3, "rules": {k: v["label"] for k, v in EXIT.items()},
           "fee": FEE, "summary": summarize(trades), "trades": trades}
    (OUT / "backtest.json").write_text(json.dumps(res, ensure_ascii=False, separators=(",", ":")), "utf-8")
    s = res["summary"]
    print("과거 검증", first, "~", dates[-1], {k: {kk: (round(vv, 3) if isinstance(vv, float) else vv) for kk, vv in v.items()} for k, v in s.items()})
    return res


# ── 오늘 ─────────────────────────────────────────────────────────────────
def news_for(code, name, today):
    d = get(f"https://m.stock.naver.com/api/news/stock/{code}?pageSize=8&page=1") or []
    best = None
    for grp in d:
        for it in grp.get("items", []):
            if not it.get("datetime", "").startswith(today):
                continue
            t = html.unescape(it.get("titleFull") or it.get("title") or "")
            row = {"t": t, "o": it.get("officeName", ""), "u": it.get("mobileNewsUrl", ""), "dt": it["datetime"]}
            if name[:2] in t or name in it.get("body", ""):
                return row
    return None


def today_run(themes, days):
    idxs = {}
    for code in ("KOSPI", "KOSDAQ"):
        x = get(f"https://m.stock.naver.com/api/index/{code}/basic") or {}
        sign = -1 if (x.get("compareToPreviousPrice") or {}).get("code") in ("4", "5") else 1
        idxs[code] = {"p": num(x.get("closePrice")), "r": sign * num(x.get("fluctuationsRatio"))}
    rows = []
    for t in themes:
        if len(t["mem"]) < 4:
            continue
        rows.append({**t, "tv": sum(m["tv"] for m in t["mem"])})
    sc = hot_rank(rows)
    for i, r in enumerate(rows):
        r["score"] = round(sc[i] * 100)
    rows.sort(key=lambda r: -r["score"])
    # 날짜: 대장 종목 시세의 마지막 날
    probe = naver_recent(rows[0]["mem"][0]["c"], 3)
    today = probe[-1][0] if probe else dt.date.today().strftime("%Y%m%d")
    # 대장: 테마 안에서 오늘 등락률과 거래대금 순위를 반씩. 수십 개 테마에 걸친 초대형주(삼성전자 등)는 감점
    cnt = {}
    for t in themes:
        for m in t["mem"]:
            cnt[m["c"]] = cnt.get(m["c"], 0) + 1

    def leaders(mem):
        a, b = pct_rank([m["r"] for m in mem]), pct_rank([m["tv"] for m in mem])
        sc = {m["c"]: (.5 * a[i] + .5 * b[i]) * (.7 if cnt.get(m["c"], 0) >= 10 else 1) for i, m in enumerate(mem)}
        return sorted(mem, key=lambda m: -sc[m["c"]])

    top = []
    for r in rows[:12]:
        mem = leaders(r["mem"])
        lead = mem[0]
        top.append({"no": r["no"], "name": r["name"], "chg": r["chg"], "up": r["up"], "dn": r["dn"], "tot": r["tot"],
                    "tv": r["tv"], "score": r["score"], "desc": r["desc"],
                    "leaders": [{k: m[k] for k in ("c", "n", "p", "r", "tv", "cap")} for m in mem[:4]],
                    "why": lead["why"], "news": news_for(lead["c"], lead["n"], today)})
    # 검색기: 뜨거운 테마 안에서만
    seen, picks = {}, []
    raw_last = days[-1][0] if days else "0"
    for r in rows[:HOT_N]:
        for m in r["mem"]:
            if m["c"] in seen or m["cap"] < MIN_CAP:
                continue
            seen[m["c"]] = r["name"]
            bars = bars_from_raw(days, m["c"])
            if len(bars) < L + 5:
                bars = naver_bars(m["c"])
            else:
                bars += [b for b in naver_recent(m["c"]) if b[0] > raw_last]
            if not bars or bars[-1][0] != today:
                continue
            sg = signal(bars, len(bars) - 1)
            if not sg:
                continue
            kind, info = sg
            if kind == "pull" and not eps_ok(m["c"]):
                continue
            C = [b[4] for b in bars]
            picks.append({"k": kind, "c": m["c"], "n": m["n"], "th": r["name"], "p": m["p"], "r": m["r"], "cap": m["cap"],
                          "tv": m["tv"], "why": m["why"], "info": {k: round(v, 3) if isinstance(v, float) else v for k, v in info.items()},
                          "news": news_for(m["c"], m["n"], today),
                          "bars": [[b[0], b[1], b[2], b[3], b[4], int(b[5])] for b in bars[-125:]],
                          "ma20": round(ma(C, 20, len(C) - 1)), "ma60": round(ma(C, 60, len(C) - 1))})
    picks.sort(key=lambda x: (x["k"] != "pull", -x["tv"]))
    # 로봇 두 개의 탑: 층별 회사 오늘 등락·5일 등락·거래대금
    towers = json.loads((ROOT / "radar" / "towers.json").read_text("utf-8"))
    info = {m["c"]: m for t in themes for m in t["mem"]}
    q = {}
    for tw in towers["towers"]:
        for it in [tw["top"]] + [x for ly in tw["layers"] for x in ly["items"]]:
            c = it.get("c")
            if not c:
                continue
            if c not in q:
                rb = naver_recent(c, 7)
                q[c] = {"p": info.get(c, {}).get("p") or rb[-1][4],
                        "r": info[c]["r"] if c in info else round((rb[-1][4] / rb[-2][4] - 1) * 100, 2),
                        "r5": round((rb[-1][4] / rb[-6][4] - 1) * 100, 2) if len(rb) >= 6 else None,
                        "v": round(rb[-1][5] / max(1, sum(b[5] for b in rb[-6:-1]) / 5), 1),
                        "tv": info.get(c, {}).get("tv", rb[-1][4] * rb[-1][5])} if len(rb) >= 2 else {}
            it.update(q[c])
    # 종목 검색용: 종목 → 속한 테마
    tmap = {}
    for t in themes:
        for m in t["mem"]:
            tmap.setdefault(m["c"], [m["n"], m["p"], m["r"], []])[3].append(t["name"])
    (OUT / "stocks.json").write_text(json.dumps(tmap, ensure_ascii=False, separators=(",", ":")), "utf-8")
    out = {"asof": today, "made": dt.datetime.utcnow().strftime("%Y-%m-%dT%H:%MZ"), "idx": idxs,
           "breadth": {"themes": len(rows), "up": sum(r["chg"] > 0 for r in rows)}, "themes": top, "picks": picks, "towers": towers,
           "rules": {k: v["label"] for k, v in EXIT.items()}}
    (OUT / "today.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), "utf-8")
    LIVE.mkdir(parents=True, exist_ok=True)
    (LIVE / f"{today}.json").write_text(json.dumps([{k: p[k] for k in ("k", "c", "n", "th", "p")} for p in picks],
                                                    ensure_ascii=False), "utf-8")
    print("오늘", today, "테마 1위", top[0]["name"], "검색기", len(picks))
    return today


def live_track():
    """실시간으로 잡힌 종목 전부를 과거 검증과 같은 규칙으로 추적"""
    trades = []
    for p in sorted(LIVE.glob("*.json")):
        d = p.stem
        for x in json.loads(p.read_text("utf-8")):
            bars = naver_bars(x["c"], pages=1)
            dates = [b[0] for b in bars]
            if d not in dates:
                continue
            res = simulate(bars, dates.index(d), x["k"])
            trades.append({"d": d, **x, "sig": x["p"], **{k: (round(v, 4) if k == "ret" else v) for k, v in res.items()}})
    (OUT / "track.json").write_text(json.dumps({"summary": summarize(trades), "trades": trades}, ensure_ascii=False,
                                               separators=(",", ":")), "utf-8")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    import os
    cache = os.environ.get("RADAR_THEMES_CACHE")
    themes = json.loads(Path(cache).read_text("utf-8")) if cache and Path(cache).exists() else fetch_themes()
    if not themes:
        sys.exit("테마 데이터를 받지 못했습니다")
    days = load_raw()
    if "--backtest" in sys.argv or not (OUT / "backtest.json").exists() or dt.date.today().weekday() == 4:
        backtest(themes, days)   # 처음 한 번 + 매주 금요일 다시 계산
    if "--backtest" not in sys.argv:
        today_run(themes, days)
        live_track()
