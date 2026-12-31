"""매일 실행: 공개 소스에서 데이터를 수집해 data/history.json, data/data.json 을 갱신합니다.
 - 키는 환경변수(GitHub Secrets)로만 받습니다:  DATA_GO_KR_KEY, ECOS_KEY
 - 어떤 소스가 실패해도 나머지는 계속 진행하고, 실패한 항목은 이전 값을 유지합니다.
"""
import os, json, csv, io, datetime as dt, urllib.request, urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from email.utils import parsedate_to_datetime

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CFG = json.load(open(ROOT / "scripts" / "config.json", encoding="utf-8"))
TODAY = dt.date.today()
BACKFILL = int(os.environ.get("BACKFILL_DAYS", "30") or 30)   # 최초 1회 365 등으로 과거 데이터 채우기
KEEP_DAYS = 800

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
    # 통계표 731Y001, 항목 0000001 (원/달러) - 코드는 ECOS 통계검색에서 확인하세요.
    url = f"https://ecos.bok.or.kr/api/StatisticSearch/{key}/json/kr/1/1000/731Y001/D/{s}/{e}/0000001"
    rows = json.loads(get(url))["StatisticSearch"]["row"]
    return {f"{r['TIME'][:4]}-{r['TIME'][4:6]}-{r['TIME'][6:]}": num(r["DATA_VALUE"]) for r in rows if num(r["DATA_VALUE"])}

# ---------- CBOT 종가 (비공식 무료 소스: Yahoo Finance 우선, 실패 시 Stooq) ----------
YAHOO = {"corn": "ZC=F", "wheat": "ZW=F", "soymeal": "ZM=F"}
STOOQ = {"corn": "zc.f", "wheat": "zw.f", "soymeal": "zm.f"}

def fetch_yahoo(sym):
    rng = "2y" if BACKFILL > 120 else "6mo"
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?range={rng}&interval=1d"
    j = json.loads(get(url))
    res = j["chart"]["result"][0]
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
    q = "serviceKey=" + _key() + "".join("&%s=%s" % (a, urllib.parse.quote(str(b))) for a, b in params.items())
    raw = get(CFG["ekape_base"] + "/" + op + "?" + q)
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        raise RuntimeError("XML 아님: " + raw[:200].decode("utf-8", "ignore"))
    if root.tag != "response":   # 공공데이터포털 공통 오류 형식
        raise RuntimeError("API 오류: " + " ".join(t.strip() for t in root.itertext() if t.strip())[:200])
    code = root.findtext(".//resultCode")
    if code not in (None, "00", "0000"):
        raise RuntimeError("resultCode=%s %s" % (code, root.findtext(".//resultMsg")))
    items = [{c.tag: (c.text or "").strip() for c in it} for it in root.iter("item")]
    total = num(root.findtext(".//totalCount"))
    return items, int(total) if total is not None else len(items)

def fetch_pig_daily():
    """돈육대표가격: 기간을 chunk_days 단위로 나눠 조회(페이지 반복)."""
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
    return (sum(p for p, _ in pairs) / len(pairs), 0) if pairs else (None, 0)

def _grade_label(g):
    return g if "등" in g else (g + "등급")

def fetch_pig_grade(target):
    """target 일자(데이터 없으면 최대 4일 전까지)의 등급별 경락가/두수 - 탕박·박피, 암·수·거세 두수 가중평균."""
    b = CFG["pig_grade"]
    if not _key():
        return None
    for back in range(5):
        d = (target - dt.timedelta(days=back)).strftime("%Y%m%d")
        acc = {}
        for skin in b["skin"]:
            for sex in b["sex"]:
                items, _ = ekape(b["op"], startYmd=d, endYmd=d, skinYn=skin, sexCd=sex, egradeExceptYn="Y")
                for i in items:
                    p, c = num(i.get(b["price_field"])), num(i.get(b["count_field"])) or 0
                    if p:
                        acc.setdefault(i.get(b["grade_field"], "?"), []).append((p, c))
        res = []
        for g, pairs in acc.items():
            p, c = _wavg(pairs)
            if c > 0:
                res.append({"name": _grade_label(g), "price": round(p), "cnt": int(c)})
        if res:
            order = {"1+등급": 0, "1등급": 1, "2등급": 2, "등외": 9}
            res.sort(key=lambda x: order.get(x["name"], 5))
            return {"date": norm_date(d), "grades": res}
    return {}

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
            p, c = _wavg(v)
            if c > 0:
                res.append({"name": r, "price": round(p), "cnt": int(c)})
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
    sample = []
    out.setdefault("pig", {})
    if "pig" in real:
        out["pig"]["series"] = ser("pig")
    else:
        sample.append("돈가")

    target = dt.date.fromisoformat(max(hist["pig"])) if "pig" in real and hist.get("pig") else TODAY
    for name, fn, key in (("pig_grade", fetch_pig_grade, "grades"), ("pig_region", fetch_pig_region, "regions")):
        try:
            t = fn(target)
            if t is None:
                status[name] = "skip(키 없음)"
            elif not t:
                status[name] = "데이터 없음 - 이전 값 유지"
            else:
                status[name] = "ok"
                if key == "grades":
                    out["pig"]["grades"] = t["grades"]; out["pig"]["grade_date"] = t["date"]
                else:
                    out["pig"]["regions"] = t
                r = out["pig"].setdefault("_real", [])
                if key not in r:
                    r.append(key)
        except Exception as e:
            status[name] = f"ERROR {e}"
    if not out["pig"].get("_real"):
        sample.append("등급별/권역별")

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
