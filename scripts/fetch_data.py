"""매일 실행: 공개 소스에서 데이터를 수집해 data/*.json 을 갱신합니다.
 - 키는 환경변수(GitHub Secrets)로만 받습니다:  DATA_GO_KR_KEY, ECOS_KEY
 - 어떤 소스가 실패해도 나머지는 계속 진행하고, 실패한 항목은 이전 값을 유지합니다.
"""
import os, json, csv, io, calendar, datetime as dt, urllib.request, urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from email.utils import parsedate_to_datetime

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CFG = json.load(open(ROOT / "scripts" / "config.json", encoding="utf-8"))
TODAY = dt.date.today()
BACKFILL = int(os.environ.get("BACKFILL_DAYS", "30") or 30)     # 최초 1회 365 등으로 과거 데이터 채우기
MAX_CALLS = int(os.environ.get("MAX_API_CALLS", "700") or 700)  # 1회 실행당 축산물 API 호출 상한(일일 한도 보호)
KEEP_DAYS = 800
CALLS = 0

def get(url, timeout=40):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 swine-dashboard"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()

def load(p, default):
    try:
        return json.load(open(p, encoding="utf-8"))
    except Exception:
        return default

def num(x):
    try:
        return float(str(x).replace(",", "").strip())
    except Exception:
        return None

def norm_date(s):
    s = s.replace("-", "").replace(".", "").replace("/", "")[:8]
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}"

# ---------- 한국은행 ECOS: 원/달러 ----------
def fetch_fx():
    key = os.environ.get("ECOS_KEY", "").strip()
    if not key:
        return None
    s = (TODAY - dt.timedelta(days=BACKFILL)).strftime("%Y%m%d"); e = TODAY.strftime("%Y%m%d")
    url = f"https://ecos.bok.or.kr/api/StatisticSearch/{key}/json/kr/1/1000/731Y001/D/{s}/{e}/0000001"
    rows = json.loads(get(url))["StatisticSearch"]["row"]
    return {f"{r['TIME'][:4]}-{r['TIME'][4:6]}-{r['TIME'][6:]}": num(r["DATA_VALUE"]) for r in rows if num(r["DATA_VALUE"])}

# ---------- CBOT 종가 (비공식 무료 소스: Yahoo Finance 우선, 실패 시 Stooq) ----------
YAHOO = {"corn": "ZC=F", "wheat": "ZW=F", "soymeal": "ZM=F"}
STOOQ = {"corn": "zc.f", "wheat": "zw.f", "soymeal": "zm.f"}

def fetch_yahoo(sym):
    rng = "2y" if BACKFILL > 120 else "6mo"
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?range={rng}&interval=1d"
    res = json.loads(get(url))["chart"]["result"][0]
    off = res.get("meta", {}).get("gmtoffset", 0) or 0
    closes = res["indicators"]["quote"][0]["close"]
    out = {}
    for t, c in zip(res.get("timestamp", []), closes):
        if c:
            out[dt.datetime.fromtimestamp(t + off, dt.timezone.utc).strftime("%Y-%m-%d")] = round(float(c), 2)
    return out

def fetch_stooq(sym):
    raw = get(f"https://stooq.com/q/d/l/?s={sym}&i=d").decode("utf-8", "ignore")
    out = {}
    for r in csv.DictReader(io.StringIO(raw)):
        v = num(r.get("Close"))
        if v and r.get("Date"):
            out[r["Date"]] = v
    if not out:
        raise RuntimeError("Stooq 응답에 데이터 없음: " + raw[:120].replace("\n", " "))
    return out

def fetch_cbot(key):
    errs = []
    for name, fn, sym in (("Yahoo", fetch_yahoo, YAHOO[key]), ("Stooq", fetch_stooq, STOOQ[key])):
        try:
            r = fn(sym)
            if r:
                return r
            errs.append(name + ": 빈 응답")
        except Exception as e:
            errs.append(f"{name}: {e}")
    raise RuntimeError(" | ".join(errs))

# ---------- 축산물품질평가원 (공공데이터포털) ----------
def _key():
    k = os.environ.get("DATA_GO_KR_KEY", "").strip()
    return urllib.parse.quote(urllib.parse.unquote(k), safe="") if k else None   # Encoding/Decoding 키 모두 허용

def ekape(op, **params):
    """API 호출 -> (items(list of dict), totalCount)."""
    global CALLS
    CALLS += 1
    q = "serviceKey=" + _key() + "".join("&%s=%s" % (a, urllib.parse.quote(str(b))) for a, b in params.items())
    raw = get(CFG["ekape_base"] + "/" + op + "?" + q)
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        raise RuntimeError("XML 아님: " + raw[:200].decode("utf-8", "ignore"))
    if root.tag != "response":
        raise RuntimeError("API 오류: " + " ".join(t.strip() for t in root.itertext() if t.strip())[:200])
    code = root.findtext(".//resultCode")
    if code not in (None, "00", "0000"):
        raise RuntimeError("resultCode=%s %s" % (code, root.findtext(".//resultMsg")))
    items = [{c.tag: (c.text or "").strip() for c in it} for it in root.iter("item")]
    total = num(root.findtext(".//totalCount"))
    return items, int(total) if total is not None else len(items)

def is_nodata(e):
    s = str(e).upper()
    return "NODATA" in s or "데이터 없음" in s or "RESULTCODE=03" in s

def fetch_pig_daily():
    """돈육대표가격(지수): 기간을 chunk_days 단위로 나눠 조회."""
    b = CFG["pig_daily"]
    if not _key():
        return None
    rows, cur = [], TODAY - dt.timedelta(days=BACKFILL)
    while cur <= TODAY:
        end = min(cur + dt.timedelta(days=b["chunk_days"] - 1), TODAY)
        page = 1
        while True:
            items, total = ekape(b["op"], startYmd=cur.strftime("%Y%m%d"), endYmd=end.strftime("%Y%m%d"), numOfRows=1000, pageNo=page)
            rows += items
            if page * 1000 >= total or not items:
                break
            page += 1
        cur = end + dt.timedelta(days=1)
    if not rows:
        return {}
    labels = {i.get(b["label_field"], "") for i in rows}
    pick = next((l for l in b["label_priority"] if l in labels), None)
    if pick is None:
        raise RuntimeError("대표가격 구분값을 찾지 못함. 응답 구분값=%s → config.json 의 label_priority 를 수정하세요." % sorted(labels))
    out = {}
    for i in rows:
        v = num(i.get(b["price_field"]))
        if i.get(b["label_field"]) == pick and v:
            out[norm_date(i[b["date_field"]])] = v
    return out

def _wavg(pairs):
    tot = sum(c for _, c in pairs)
    if tot > 0:
        return sum(p * c for p, c in pairs) / tot, tot
    return None

# ----- 등급별 경락가격: 전국(제주 제외) / 제주 / 부경축공 -----
AGG_NAMES = {"전체", "합계", "계", "소계", "평균"}
def is_out(g):          # 등외 여부
    return "등외" in g or g.upper() in ("E", "외")
def grade_label(g):
    return g if ("등" in g or not g) else g + "등급"

_memo = {}
GRADE_NAMES_SEEN = set()
def pig_stats(start, end):
    """기간(start~end)의 탕박 돼지 경락 통계. 반환: {"nat":(가격,두수)|None, "jeju":..., "bk":..., "grades":[...]}"""
    k = (start, end)
    if k in _memo:
        return _memo[k]
    b = CFG["pig_grade"]
    rows = []
    for sex in b["sex"]:
        try:
            items, _ = ekape(b["op"], startYmd=start.strftime("%Y%m%d"), endYmd=end.strftime("%Y%m%d"),
                             skinYn=b["skin"], sexCd=sex, egradeExceptYn="Y")
            rows += items
        except RuntimeError as e:
            if not is_nodata(e):
                raise
    acc = {c: [] for c in b["cols"] if c != "all"}
    grades = {}
    for r in rows:
        g = r.get(b["grade_field"], "").strip()
        if g in AGG_NAMES:
            continue
        GRADE_NAMES_SEEN.add(g)
        out = is_out(g)
        for c, (pf, cf) in b["cols"].items():
            p, n = num(r.get(pf)), num(r.get(cf)) or 0
            if not p or n <= 0:
                continue
            if c == "all":
                grades.setdefault(grade_label(g), []).append((p, n))
            elif not out:           # 등외 제외
                acc[c].append((p, n))
    res = {c: _wavg(v) for c, v in acc.items()}
    gl = []
    for g, pairs in grades.items():
        w = _wavg(pairs)
        if w:
            gl.append({"name": g, "price": round(w[0]), "cnt": int(w[1])})
    order = {"1+등급": 0, "1등급": 1, "2등급": 2, "등외": 9}
    gl.sort(key=lambda x: order.get(x["name"], 5))
    res["grades"] = gl
    _memo[k] = res
    return res

def month_range(y, m):
    return dt.date(y, m, 1), dt.date(y, m, calendar.monthrange(y, m)[1])

CARD_DEFS = [("nat", "전국(등외, 제주 제외)"), ("jeju", "제주도(등외 제외)"), ("bk", "부경축공(등외 제외)")]

def compute_pig_cards():
    """KAPE 돼지 경락가격 패널과 같은 구성: 현재가 + 4가지 비교."""
    if not _key():
        return None
    target = cur = None
    for back in range(8):
        d = TODAY - dt.timedelta(days=back)
        s = pig_stats(d, d)
        if s["nat"]:
            target, cur = d, s
            break
    if not target:
        return {}
    r1 = pig_stats(target - dt.timedelta(days=7), target - dt.timedelta(days=7))                  # 전주 동요일
    mon = target - dt.timedelta(days=target.weekday() + 7)
    r2 = pig_stats(mon, mon + dt.timedelta(days=6))                                              # 전주 일평균(월~일)
    a, z = month_range(target.year - 1, target.month)
    r3 = pig_stats(a, z)                                                                         # 전년 동월 일평균
    r4s = []
    for y in range(1, 6):                                                                        # 평년 동월 일평균 (직전 5개년 평균)
        a, z = month_range(target.year - y, target.month)
        r4s.append(pig_stats(a, z))
    labels = ["전주 동요일 대비", "전주 일평균 대비", "전년 동월 일평균 대비", "평년 동월 일평균 대비"]
    cards = []
    for key, title in CARD_DEFS:
        if not cur[key]:
            continue
        price = cur[key][0]
        refs = [r1[key], r2[key], r3[key]]
        vals = [x[0] for x in (s[key] for s in r4s) if x]
        refs.append((sum(vals) / len(vals), 0) if vals else None)
        cmp = []
        for lb, ref in zip(labels, refs):
            if ref and ref[0]:
                diff = price - ref[0]
                cmp.append({"label": lb, "diff": round(diff), "pct": round(diff / ref[0] * 100, 1)})
            else:
                cmp.append({"label": lb, "diff": None, "pct": None})
        cards.append({"key": key, "title": title, "price": round(price), "cnt": int(cur[key][1]), "cmp": cmp})
    return {"date": target.isoformat(), "cards": cards, "grades": cur["grades"], "target": target}

def update_nat_history():
    """일별 전국 경락가(등외·제주 제외) 이력 누적. 호출 상한까지 최근일부터 채움."""
    p = DATA / "pig_nat.json"
    H = load(p, {"rows": {}, "empty": []})
    rows, empty = H.get("rows", {}), set(H.get("empty", []))
    d, start = TODAY, TODAY - dt.timedelta(days=BACKFILL)
    stopped = None
    while d >= start:
        iso = d.isoformat()
        recent = (TODAY - d).days <= 2          # 최근 2일은 늦게 확정될 수 있어 매번 다시 조회
        if d.weekday() != 6 and (recent or (iso not in rows and iso not in empty)):
            if CALLS + 3 > MAX_CALLS:
                stopped = iso
                break
            try:
                s = pig_stats(d, d)
            except Exception as e:
                stopped = f"{iso} ERROR {e}"
                break
            if s["nat"]:
                rows[iso] = round(s["nat"][0])
            elif not recent:
                empty.add(iso)
        d -= dt.timedelta(days=1)
    cut = (TODAY - dt.timedelta(days=KEEP_DAYS)).isoformat()
    rows = {k: v for k, v in rows.items() if k >= cut}
    json.dump({"rows": rows, "empty": sorted(x for x in empty if x >= cut)}, open(p, "w", encoding="utf-8"), ensure_ascii=False)
    return sorted(rows.items()), stopped

def fetch_pig_region(target):
    b = CFG["pig_region"]
    if not _key():
        return None
    for back in range(5):
        d = (target - dt.timedelta(days=back)).strftime("%Y%m%d")
        items, _ = ekape(b["op"], baseYmd=d)
        acc = {}
        for i in items:
            p, c = num(i.get(b["price_field"])), num(i.get(b["count_field"])) or 0
            if p:
                acc.setdefault(i.get(b["region_field"], "?"), []).append((p, c))
        res = []
        for r, v in acc.items():
            w = _wavg(v)
            if w:
                res.append({"name": r, "price": round(w[0]), "cnt": int(w[1])})
        if res:
            return res
    return []

# ---------- 뉴스 (Google News RSS: 제목·링크만) ----------
def fetch_news(q):
    url = "https://news.google.com/rss/search?q=" + urllib.parse.quote(q + " when:30d") + "&hl=ko&gl=KR&ceid=KR:ko"
    items = []
    for it in ET.fromstring(get(url)).iter("item"):
        try:
            d = parsedate_to_datetime(it.findtext("pubDate")).date().isoformat()
        except Exception:
            d = ""
        items.append({"title": it.findtext("title", ""), "link": it.findtext("link", ""), "source": it.findtext("source", ""), "date": d})
    return items[:6]

def main():
    old = load(DATA / "data.json", {})
    hist = load(DATA / "history.json", {})
    real = set(hist.get("_real", []))
    status = {}

    def merge(key, new):
        if not new:
            return
        if key not in real:           # 처음 실제 데이터가 들어오면 샘플 이력은 버림
            hist[key] = {}
            real.add(key)
        hist.setdefault(key, {}).update(new)

    jobs = {"pig": fetch_pig_daily, "fx": fetch_fx, **{k: (lambda k=k: fetch_cbot(k)) for k in YAHOO}}
    for key, fn in jobs.items():
        try:
            r = fn(); merge(key, r)
            status[key] = "ok(%d일)" % len(r) if r else ("skip(키 없음)" if r is None else "데이터 없음")
        except Exception as e:
            status[key] = f"ERROR {e}"

    cut = (TODAY - dt.timedelta(days=KEEP_DAYS)).isoformat()
    for k in list(hist):
        if not k.startswith("_"):
            hist[k] = {d: v for d, v in hist[k].items() if d >= cut}
    hist["_real"] = sorted(real)
    json.dump(hist, open(DATA / "history.json", "w", encoding="utf-8"), ensure_ascii=False)

    ser = lambda k: sorted(hist.get(k, {}).items())
    out = old if old else {}
    out.setdefault("pig", {})
    if "pig" in real:
        out["pig"]["series"] = ser("pig")          # 돈육대표가격(지수)

    # --- 경락가격 카드(전국/제주/부경축공) + 등급별 ---
    target = None
    try:
        pc = compute_pig_cards()
        if pc is None:
            status["pig_cards"] = "skip(키 없음)"
        elif not pc:
            status["pig_cards"] = "최근 8일 데이터 없음 - 이전 값 유지"
        else:
            target = pc["target"]
            out["pig"]["cards"] = pc["cards"]; out["pig"]["card_date"] = pc["date"]
            out["pig"]["grades"] = pc["grades"]; out["pig"]["grade_date"] = pc["date"]
            status["pig_cards"] = "ok(" + pc["date"] + ")"
    except Exception as e:
        status["pig_cards"] = f"ERROR {e}"
    try:
        series, stopped = update_nat_history()
        if series:
            out["pig"]["nat_series"] = series
        status["pig_nat_history"] = "ok(%d일)" % len(series) + (f" · 호출상한으로 중단: {stopped} 이전은 다음 실행에서 이어서 채움" if stopped else "")
    except Exception as e:
        status["pig_nat_history"] = f"ERROR {e}"
    try:
        rg = fetch_pig_region(target or TODAY)
        if rg is None:
            status["pig_region"] = "skip(키 없음)"
        elif rg:
            out["pig"]["regions"] = rg; status["pig_region"] = "ok"
        else:
            status["pig_region"] = "데이터 없음 - 이전 값 유지"
    except Exception as e:
        status["pig_region"] = f"ERROR {e}"
    status["grade_names_seen"] = sorted(GRADE_NAMES_SEEN)
    status["api_calls"] = CALLS

    sample = []
    if not out["pig"].get("cards") and "pig" not in real:
        sample.append("돈가")
    if not out["pig"].get("grades"):
        sample.append("등급별")
    if not out["pig"].get("regions"):
        sample.append("권역별")
    if "fx" in real:
        out["fx"] = {"series": ser("fx")}
    else:
        sample.append("환율")
    if not all(k in real for k in YAHOO):
        sample.append("CBOT")
    for k, lbl, unit in (("corn", "옥수수", "¢/bu"), ("wheat", "소맥", "¢/bu"), ("soymeal", "대두박", "$/st")):
        if k in real:
            out.setdefault("cbot", {})[k] = {"label": lbl, "unit": unit, "series": ser(k)}

    news = {}
    for name, q in CFG["news_queries"].items():
        try:
            news[name] = fetch_news(q)
        except Exception as e:
            status["news:" + name] = f"ERROR {e}"
    if news:
        out["news"] = {**out.get("news", {}), **news}
    else:
        sample.append("뉴스")

    out["sample_sections"] = sample
    out["updated"] = dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).strftime("%Y-%m-%dT%H:%M")
    json.dump(out, open(DATA / "data.json", "w", encoding="utf-8"), ensure_ascii=False)
    print(json.dumps(status, ensure_ascii=False, indent=1))
    print("sample sections:", sample)

if __name__ == "__main__":
    main()
