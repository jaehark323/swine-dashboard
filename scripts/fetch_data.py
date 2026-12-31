"""매일 실행: 공개 소스에서 데이터를 수집해 data/history.json, data/data.json 을 갱신합니다.
 - 키는 환경변수(GitHub Secrets)로만 받습니다:  DATA_GO_KR_KEY, ECOS_KEY
 - 어떤 소스가 실패해도 나머지는 계속 진행하고, 실패한 항목은 이전 값을 유지합니다.
"""
import os, sys, json, csv, io, datetime as dt, urllib.request, urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from email.utils import parsedate_to_datetime

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CFG = json.load(open(ROOT / "scripts" / "config.json", encoding="utf-8"))
TODAY = dt.date.today()
BACKFILL = int(os.environ.get("BACKFILL_DAYS", "30"))   # 최초 실행 시 환경변수로 늘려서 과거 데이터를 채울 수 있음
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

# ---------- 한국은행 ECOS: 원/달러 ----------
def fetch_fx():
    key = os.environ.get("ECOS_KEY")
    if not key:
        return None
    s = (TODAY - dt.timedelta(days=BACKFILL)).strftime("%Y%m%d"); e = TODAY.strftime("%Y%m%d")
    # 통계표 731Y001, 항목 0000001 (원/달러) - 통계표/항목 코드는 ECOS 통계검색에서 확인하세요.
    url = f"https://ecos.bok.or.kr/api/StatisticSearch/{key}/json/kr/1/1000/731Y001/D/{s}/{e}/0000001"
    rows = json.loads(get(url))["StatisticSearch"]["row"]
    return {f"{r['TIME'][:4]}-{r['TIME'][4:6]}-{r['TIME'][6:]}": num(r["DATA_VALUE"]) for r in rows if num(r["DATA_VALUE"])}

# ---------- CBOT 종가 (비공식 무료 소스: Stooq CSV) ----------
STOOQ = {"corn": "zc.f", "wheat": "zw.f", "soymeal": "zm.f"}
def fetch_stooq(sym):
    txt = get(f"https://stooq.com/q/d/l/?s={sym}&i=d").decode("utf-8", "ignore")
    out = {}
    for r in csv.DictReader(io.StringIO(txt)):
        v = num(r.get("Close"))
        if v and r.get("Date"):
            out[r["Date"]] = v
    return out

# ---------- 축산물품질평가원 (공공데이터포털) ----------
def xml_items(raw):
    root = ET.fromstring(raw)
    code = root.findtext(".//resultCode")
    if code not in (None, "00"):
        raise RuntimeError("API resultCode=" + str(code) + " " + str(root.findtext(".//resultMsg")))
    return [{c.tag: (c.text or "").strip() for c in it} for it in root.iter("item")]

def call_ekape(block):
    key = os.environ.get("DATA_GO_KR_KEY")
    if not key or not block.get("url"):
        return None
    start = (TODAY - dt.timedelta(days=BACKFILL)).strftime("%Y%m%d"); end = TODAY.strftime("%Y%m%d")
    params = {k: v.format(start=start, end=end) for k, v in block["params"].items()}
    params["serviceKey"] = key
    q = urllib.parse.urlencode(params, quote_via=urllib.parse.quote, safe="%")   # 키가 이미 URL-encode 된 값이면 % 유지
    return xml_items(get(block["url"] + "?" + q))

def norm_date(s):
    s = s.replace("-", "").replace(".", "").replace("/", "")[:8]
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}"

def fetch_pig_daily():
    b = CFG["pig_daily"]; items = call_ekape(b)
    if items is None:
        return None
    return {norm_date(i[b["date_field"]]): num(i[b["price_field"]]) for i in items if num(i.get(b["price_field"]))}

def fetch_pig_table(name, label_key):
    b = CFG[name]; items = call_ekape(b)
    if items is None:
        return None
    out = []
    for i in items:
        p = num(i.get(b["price_field"]))
        if p:
            row = {"name": i.get(b[label_key], ""), "price": p}
            if b.get("count_field"):
                row["cnt"] = int(num(i.get(b["count_field"])) or 0)
            out.append(row)
    return out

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

    jobs = {
        "pig": fetch_pig_daily, "fx": fetch_fx,
        **{k: (lambda s=s: fetch_stooq(s)) for k, s in STOOQ.items()},
    }
    for key, fn in jobs.items():
        try:
            r = fn(); merge(key, r); status[key] = "ok" if r else "skip(설정/키 없음)"
        except Exception as e:
            status[key] = f"ERROR {e}"

    for k in list(hist):
        if k.startswith("_"):
            continue
        cut = (TODAY - dt.timedelta(days=KEEP_DAYS)).isoformat()
        hist[k] = {d: v for d, v in hist[k].items() if d >= cut}
    hist["_real"] = sorted(real)
    json.dump(hist, open(DATA / "history.json", "w", encoding="utf-8"), ensure_ascii=False)

    ser = lambda k: sorted(hist.get(k, {}).items())
    out = old if old else {}
    sample = []
    if "pig" in real:
        out.setdefault("pig", {})["series"] = ser("pig")
    else:
        sample.append("돈가")
    for name, key, label in (("pig_grade", "grades", "grade_field"), ("pig_region", "regions", "region_field")):
        try:
            t = fetch_pig_table(name, label)
            status[name] = "ok" if t else "skip(설정/키 없음)"
            if t:
                out.setdefault("pig", {})[key] = t
                if key == "grades":
                    out["pig"]["grade_date"] = TODAY.isoformat()
                out["pig"].setdefault("_real", []).append(key)
        except Exception as e:
            status[name] = f"ERROR {e}"
    if "grades" not in out.get("pig", {}).get("_real", []) and "regions" not in out.get("pig", {}).get("_real", []):
        sample.append("등급별/권역별")
    if "fx" in real:
        out["fx"] = {"series": ser("fx")}
    else:
        sample.append("환율")
    if all(k in real for k in STOOQ):
        pass
    else:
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
        for k in news:
            pass
    else:
        sample.append("뉴스")

    out["sample_sections"] = sample
    out["updated"] = dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).strftime("%Y-%m-%dT%H:%M")
    json.dump(out, open(DATA / "data.json", "w", encoding="utf-8"), ensure_ascii=False)
    print(json.dumps(status, ensure_ascii=False, indent=1))
    print("sample sections:", sample)

if __name__ == "__main__":
    main()
