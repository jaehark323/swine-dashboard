"""매일 실행: 공개 소스에서 데이터를 수집해 data/*.json 을 갱신합니다.
 - 키는 환경변수(GitHub Secrets)로만 받습니다:  DATA_GO_KR_KEY, ECOS_KEY, MAFRA_API_KEY
 - 어떤 소스가 실패해도 나머지는 계속 진행하고, 실패한 항목은 이전 값을 유지합니다.
 - 돼지·한우 경락가격은 KAPE 산출 방식(전체거래대금 ÷ 전체거래중량, kg 가중평균)으로 계산합니다(auct/pigPriceDetail, auct/cattlePriceDetail).
"""
import os, json, csv, io, calendar, statistics, datetime as dt, urllib.request, urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from email.utils import parsedate_to_datetime

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CFG = json.load(open(ROOT / "scripts" / "config.json", encoding="utf-8"))
KST = dt.timezone(dt.timedelta(hours=9))
TODAY = dt.datetime.now(KST).date()
BACKFILL = int(os.environ.get("BACKFILL_DAYS", "30") or 30)     # 최초 1회 365 등으로 과거 데이터 채우기
HIST_CAP = int(os.environ.get("HIST_CALL_CAP", "200") or 200)   # 축종별 '일별 이력 채우기'에 쓰는 호출 상한(일일 한도 보호)
MIN_RATIO = float(CFG.get("min_ratio", 0.3))                    # 두수가 최근 7일 중앙값의 이 비율 미만이면 '집계 중'으로 보고 제외
KEEP_DAYS = 800
PIG_VER = 2                                                     # 돼지 계산 방식 버전(바뀌면 이전 돼지 이력·캐시는 버림)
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


# ----- 경락가격 공용 로직 -----
AGG_NAMES = {"전체", "합계", "계", "소계", "평균"}


def is_out(g):          # 등외 여부
    return "등외" in g or g.upper() in ("E", "외")


def grade_label(g):
    return g if ("등" in g or not g) else g + "등급"


_rows_memo = {}
_NOPAGE = set()
GRADE_NAMES_SEEN = {"pig": set(), "cattle": set()}


def grade_rows(op, start, end, sexes, extra):
    """기간 내 등급별 경락 행(pigGrade·cattle 용). 성별 코드별로 조회해 합침(같은 조건 재호출은 캐시). 페이지가 여러 개면 모두 가져옴."""
    k = (op, start, end, tuple(sexes), tuple(sorted(extra.items())))
    if k in _rows_memo:
        return _rows_memo[k]
    rows = []
    for sex in sexes:
        page = 1
        while True:
            params = dict(startYmd=start.strftime("%Y%m%d"), endYmd=end.strftime("%Y%m%d"), sexCd=sex, **extra)
            if op not in _NOPAGE:
                params.update(numOfRows=1000, pageNo=page)
            try:
                items, total = ekape(op, **params)
            except RuntimeError as e:
                if op not in _NOPAGE and ("PARAMETER" in str(e).upper() or "resultCode=10" in str(e)):
                    _NOPAGE.add(op)        # 이 API가 페이지 변수를 받지 않으면 빼고 다시 호출
                    continue
                if is_nodata(e):
                    break
                raise
            rows += items
            if op in _NOPAGE or page * 1000 >= total or not items:
                break
            page += 1
    _rows_memo[k] = rows
    return rows


def month_range(y, m):
    return dt.date(y, m, 1), dt.date(y, m, calendar.monthrange(y, m)[1])


# ===== 돼지: auct/pigPriceDetail (거래대금·거래중량으로 KAPE 방식 kg 가중평균) =====
PC = {"ver": PIG_VER, "c": {}}          # 확정된 과거 기간 조회 결과 캐시(data/pig_cache.json)
_dm = {}
_psmemo = {}
SUSPECT = {"all_lt_jeju": False}


def pc_load():
    global PC
    PC = load(DATA / "pig_cache.json", {})
    if PC.get("ver") != PIG_VER or not isinstance(PC.get("c"), dict):
        PC = {"ver": PIG_VER, "c": {}}


def pc_save():
    cut = (TODAY - dt.timedelta(days=KEEP_DAYS)).isoformat()
    keep = {}
    for k, v in PC["c"].items():
        s, e = k.split("|")[:2]
        if s == e and e < cut:          # 오래된 하루짜리 항목만 정리(평년 계산용 월 단위 항목은 유지)
            continue
        keep[k] = v
    PC["c"] = keep
    json.dump(PC, open(DATA / "pig_cache.json", "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))


def pig_comp(start, end, mkt):
    """기간(start~end)의 돼지 경락 합계. mkt: all(전체 도매시장) / jeju / bk.
    반환: {등급명: [거래대금(원), 거래중량(kg), 경락두수]}"""
    b = CFG["pig_detail"]
    sk = "".join(b["skins"])
    mk = (start, end, mkt)
    if mk in _dm:
        return _dm[mk]
    ck = f"{start.isoformat()}|{end.isoformat()}|{mkt}|{sk}"
    final = end <= TODAY - dt.timedelta(days=10)       # 10일 이상 지난 기간은 값이 확정된 것으로 보고 캐시
    if final and ck in PC["c"]:
        _dm[mk] = PC["c"][ck]
        return _dm[mk]
    if mkt == "all":
        codes = b["markets"] if b.get("all_mode") == "sum_markets" else [None]
    else:
        codes = [b[mkt]]
    grades = {}
    for code in codes:
        for skin in b["skins"]:
            for sex in b["sex"]:
                params = dict(startYmd=start.strftime("%Y%m%d"), endYmd=end.strftime("%Y%m%d"), skinYn=skin, sexCd=sex)
                if code:
                    params["abattCd"] = code
                try:
                    items, _ = ekape(b["op"], **params)
                except RuntimeError as e:
                    if is_nodata(e):
                        continue
                    raise
                for r in items:
                    g = r.get("gradeNm", "").strip()
                    if not g or g in AGG_NAMES:
                        continue
                    amt, w, n = num(r.get("sumAuctAmt")), num(r.get("sumWeight")), num(r.get("auctCnt")) or 0
                    if not amt or not w or w <= 0:
                        continue
                    GRADE_NAMES_SEEN["pig"].add(g)
                    x = grades.setdefault(g, [0.0, 0.0, 0.0])
                    x[0] += amt; x[1] += w; x[2] += n
    _dm[mk] = grades
    if final:
        PC["c"][ck] = grades
    return grades


def _price(rows, skip_out=True):
    amt = w = n = 0.0
    for g, (a, ww, nn) in rows.items():
        if skip_out and is_out(g):
            continue
        amt += a; w += ww; n += nn
    return (amt / w, n) if w > 0 and n > 0 else None


class PigStats:
    """get('nat'|'jeju'|'bk'|'total') -> (kg 가중평균 가격, 두수) | None,  ['grades'] -> 등급별 목록. 필요한 조회만 지연 실행."""

    def __init__(self, s, e):
        self.s, self.e, self._c = s, e, {}

    def get(self, key):
        if key not in self._c:
            self._c[key] = self._calc(key)
        return self._c[key]

    __getitem__ = get

    def _calc(self, key):
        s, e = self.s, self.e
        if key == "jeju":
            return _price(pig_comp(s, e, "jeju"))
        if key == "bk":
            return _price(pig_comp(s, e, "bk"))
        if key == "total":                      # 전체 시장(등외 포함): 집계 완료 여부 판단용
            return _price(pig_comp(s, e, "all"), skip_out=False)
        if key == "nat":                        # 전국(제주 제외, 등외 제외) = 전체 − 제주
            a, j = pig_comp(s, e, "all"), pig_comp(s, e, "jeju")
            diff = {}
            for g, (amt, w, n) in a.items():
                ja = j.get(g, [0, 0, 0])
                if ja[1] > w + 1e-6:
                    SUSPECT["all_lt_jeju"] = True
                diff[g] = [amt - ja[0], w - ja[1], n - ja[2]]
            return _price(diff)
        if key == "grades":
            out = []
            for g, (amt, w, n) in pig_comp(s, e, "all").items():
                if w > 0 and n > 0:
                    out.append({"name": grade_label(g), "price": round(amt / w), "cnt": int(n)})
            order = {"1+등급": 0, "1등급": 1, "2등급": 2, "등외": 9}
            out.sort(key=lambda x: order.get(x["name"], 5))
            return out
        return None


def pig_stats(start, end):
    k = (start, end)
    if k not in _psmemo:
        _psmemo[k] = PigStats(start, end)
    return _psmemo[k]


def _count(rows, cf, gf):
    return sum((num(r.get(cf)) or 0) for r in rows if r.get(gf, "").strip() not in AGG_NAMES)


def pig_volume(start, end):
    """도매시장 경락두수(전체=탕박+박피, 탕박). pigGrade API 의 등급별 두수 합."""
    b = CFG["pig_grade"]; cf = b["cols"]["all"][1]; gf = b["grade_field"]
    tb = _count(grade_rows(b["op"], start, end, b["sex"], {"skinYn": "Y", "egradeExceptYn": "Y"}), cf, gf)
    pk = _count(grade_rows(b["op"], start, end, b["sex"], {"skinYn": "N", "egradeExceptYn": "Y"}), cf, gf)
    return {"total": tb + pk, "tb": tb}


def pig_check(d):
    """점검: (1) 제주·부경 포함 여부, (2) 전체 시장 조회(abattCd 생략) 두수가 pigGrade API 합계와 맞는지."""
    a, j, k = pig_comp(d, d, "all"), pig_comp(d, d, "jeju"), pig_comp(d, d, "bk")
    cnt = lambda c: int(sum(v[2] for v in c.values()))
    ca, cj, ck = cnt(a), cnt(j), cnt(k)
    msg = f"{d.isoformat()} 전체시장 {ca:,}두(등외 포함), 제주 {cj:,}두, 부경축공 {ck:,}두"
    bad = ca <= 0 or ca < cj or ca < ck or SUSPECT["all_lt_jeju"]
    skins = CFG["pig_detail"]["skins"]
    if len(skins) == 1:
        try:
            gb = CFG["pig_grade"]; gf = gb["grade_field"]
            rows = grade_rows(gb["op"], d, d, gb["sex"], {"skinYn": skins[0], "egradeExceptYn": "Y"})
            ref = sum((num(r.get(gb["cols"]["all"][1])) or 0) for r in rows
                      if r.get(gf, "").strip() not in AGG_NAMES and not is_out(r.get(gf, "")))
            mine = sum(v[2] for g, v in a.items() if not is_out(g))
            msg += f" · 비교: 상세API {mine:,.0f}두 / pigGrade {ref:,.0f}두"
            if ref > 0 and abs(mine - ref) / ref > 0.03:
                bad = True
        except Exception as e:
            msg += f" · pigGrade 비교 실패({e})"
    if bad:
        msg += " → 경고: 전체 시장 조회가 맞지 않는 것으로 보임. config.json 의 pig_detail.all_mode 를 'sum_markets'로 바꿔 보세요"
    return msg


PIG_CARDS = [("nat", "전국(등외, 제주 제외)"), ("jeju", "제주도(등외 제외)"), ("bk", "부경축공(등외 제외)")]
PIG_VOL = [("total", "전체(탕박+박피)"), ("tb", "탕박")]

# ===== 한우: auct/cattlePriceDetail (거래대금·거래중량으로 kg 가중평균, 돼지와 같은 방식) =====
CAT_VER = 2                              # 한우 계산 방식 버전(바뀌면 이전 한우 이력은 버림)
_cdm = {}
_csmemo = {}


def cattle_comp(start, end, mkt, sex, defect):
    """기간(start~end)의 한우 경락 합계. mkt: all(전체 도매시장) / eum(농협음성). 반환: {gradeType: {등급명: [거래대금, 거래중량, 두수]}}.
    같은 도체가 gradeType(예: A=육량, B=육질)별로 한 번씩 나올 수 있어 gradeType 을 구분해 보관합니다."""
    b = CFG["cattle_detail"]
    mk = (start, end, mkt, sex, defect)
    if mk in _cdm:
        return _cdm[mk]
    ck = f"{start.isoformat()}|{end.isoformat()}|C-{mkt}-{sex}-{defect}"
    final = end <= TODAY - dt.timedelta(days=10)
    if final and ck in PC["c"]:
        _cdm[mk] = PC["c"][ck]
        return _cdm[mk]
    params = dict(startYmd=start.strftime("%Y%m%d"), endYmd=end.strftime("%Y%m%d"), breedCd=b["breed"], sexCd=sex, defectIncludeYn=defect)
    code = b.get("eum") if mkt == "eum" else b.get("all_code")
    if code:
        params["abattCode"] = code          # 한우 상세 API 의 도매시장 변수명은 abattCode (돼지는 abattCd)
    types = {}
    try:
        items, _ = ekape(b["op"], **params)
    except RuntimeError as e:
        if not is_nodata(e):
            raise
        items = []
    for r in items:
        g = r.get("gradeNm", "").strip()
        if not g or g in AGG_NAMES:
            continue
        amt, w, n = num(r.get("sumAuctAmt")), num(r.get("sumWeight")), num(r.get("auctCnt")) or 0
        if not amt or not w or w <= 0:
            continue
        gt = r.get("gradeType", "").strip()
        GRADE_NAMES_SEEN["cattle"].add(f"{gt}:{g}")
        x = types.setdefault(gt, {}).setdefault(g, [0.0, 0.0, 0.0])
        x[0] += amt; x[1] += w; x[2] += n
    _cdm[mk] = types
    if final:
        PC["c"][ck] = types
    return types


def _tot(rows):
    return sum(v[2] for v in rows.values())


def pick_type(types):
    """사용할 gradeType 선택: config 에 grade_type 이 있으면 그것, 없으면 '등외' 행이 있는 타입(=전체 도체를 포괄) 중 두수가 많은 쪽."""
    if not types:
        return None
    want = CFG["cattle_detail"].get("grade_type", "")
    if want and want in types:
        return want
    pool = [t for t in types if any(is_out(g) for g in types[t])] or list(types)
    return max(pool, key=lambda t: _tot(types[t]))


def cattle_price(types, skip_out=True):
    t = pick_type(types)
    if t is None:
        return None
    amt = w = n = 0.0
    for g, (a, ww, nn) in types[t].items():
        if skip_out and is_out(g):
            continue
        amt += a; w += ww; n += nn
    return (amt / w, n) if w > 0 and n > 0 else None


class CattleStats:
    """get('cow_nat'|'steer_nat'|'steer_eum') -> (kg 가중평균 가격, 두수) | None. 필요한 조회만 지연 실행."""

    def __init__(self, s, e):
        self.s, self.e, self._c = s, e, {}

    def get(self, key):
        if key not in self._c:
            b = CFG["cattle_detail"]
            sk, m = key.split("_", 1)
            sex = b["sex"].get(sk)
            self._c[key] = cattle_price(cattle_comp(self.s, self.e, "eum" if m == "eum" else "all", sex, b["defect_price"])) if sex else None
        return self._c[key]

    __getitem__ = get


def cattle_stats(start, end):
    k = (start, end)
    if k not in _csmemo:
        _csmemo[k] = CattleStats(start, end)
    return _csmemo[k]


def cattle_volume(start, end):
    """도매시장 한우 경락두수(결함 포함, 등외 포함): 전체(암·수·거세·기타)와 거세우."""
    b = CFG["cattle_detail"]
    total = steer = 0
    for sex in b["vol_sexes"]:
        types = cattle_comp(start, end, "all", sex, b["defect_vol"])
        t = pick_type(types)
        n = _tot(types[t]) if t else 0
        total += n
        if sex == b["sex"]["steer"]:
            steer = n
    return {"total": total, "steer": steer}


def cattle_check(d):
    """점검: gradeType 별 합계가 서로 맞는지, 농협음성 조회가 비어 있지 않은지."""
    b = CFG["cattle_detail"]
    types = cattle_comp(d, d, "all", b["sex"]["steer"], b["defect_price"])
    eum = cattle_comp(d, d, "eum", b["sex"]["steer"], b["defect_price"])
    parts, tots = [], []
    for t, rows in sorted(types.items()):
        n = int(_tot(rows)); tots.append(n)
        parts.append("%s=%s두%s" % (t or "(없음)", f"{n:,}", "·등외 있음" if any(is_out(g) for g in rows) else ""))
    chosen = pick_type(types)
    en = int(_tot(eum[pick_type(eum)])) if eum and pick_type(eum) else 0
    msg = "%s 거세 전체시장 gradeType별 두수 [%s] → 사용: %s · 농협음성 %s두" % (d.isoformat(), ", ".join(parts), chosen or "-", f"{en:,}")
    if len(tots) > 1 and min(tots) > 0 and max(tots) / min(tots) > 1.03:
        msg += " → 참고: gradeType별 두수가 다름(포괄 범위가 다른 것으로 보임). 가격이 KAPE와 다르면 config.json cattle_detail.grade_type 을 'A' 또는 'B'로 지정해 보세요"
    if not tots:
        msg += " → 경고: 전체 시장 조회 결과 없음"
    elif en == 0:
        msg += " → 경고: 농협음성(코드 %s) 결과 없음. 도매시장코드가 맞는지 확인 필요" % b.get("eum")
    elif tots and en > max(tots):
        msg += " → 경고: 농협음성이 전체보다 큼. 전체 시장 조회(abattCode 생략)가 맞지 않는 것으로 보임"
    return msg


CATTLE_CARDS = [("cow_nat", "전국 암소(결함, 등외 제외)"), ("steer_nat", "전국 거세(결함, 등외 제외)"), ("steer_eum", "농협음성 거세(결함, 등외 제외)")]
CATTLE_VOL = [("total", "전체"), ("steer", "거세우")]


# ----- 집계 중인 날(두수가 비정상적으로 적은 날) 판별 -----
def complete_day(stats, key, d):
    """해당일 두수가 직전 7일 중앙값의 MIN_RATIO 이상이면 '집계 완료'로 간주. 비교 자료가 3일 미만이면 완료로 간주."""
    cur = stats(d, d).get(key)
    if not cur:
        return False
    prior = []
    for i in range(1, 8):
        v = stats(d - dt.timedelta(days=i), d - dt.timedelta(days=i)).get(key)
        if v and v[1] > 0:
            prior.append(v[1])
    if len(prior) < 3:
        return True
    return cur[1] >= MIN_RATIO * statistics.median(prior)


# ----- 공용: 현재가 + 4가지 비교 카드 / 주간 두수 -----
def make_cards(stats, defs, ckey=None):
    main = defs[0][0]
    ckey = ckey or main                      # ckey: 집계 완료 판단에 쓰는 (조회가 가벼운) 항목
    target, diag = None, []
    for back in range(10):
        d = TODAY - dt.timedelta(days=back)
        v = stats(d, d).get(ckey)
        if not v:
            continue
        ok = complete_day(stats, ckey, d)
        diag.append("%s %s두 %s원%s" % (d.isoformat(), f"{int(v[1]):,}", f"{round(v[0]):,}", "" if ok else " (집계중 제외)"))
        if ok and target is None and stats(d, d).get(main):
            target = d
    if not target:
        return {}
    labels = ["전주 동요일 대비", "전주 일평균 대비", "전년 동월 일평균 대비", "평년 동월 일평균 대비"]
    cards = []
    for key, title in defs:
        dk = None
        for back in range(7):      # 해당 항목 자료가 기준일에 없으면(예: 제주) 직전 자료일 사용
            d = target - dt.timedelta(days=back)
            if stats(d, d).get(key):
                dk = d
                break
        if not dk:
            continue
        cur = stats(dk, dk)[key]
        d7 = dk - dt.timedelta(days=7)
        mon = dk - dt.timedelta(days=dk.weekday() + 7)
        refs = [stats(d7, d7).get(key),                                                   # 전주 동요일
                stats(mon, mon + dt.timedelta(days=6)).get(key),                          # 전주 일평균(월~일)
                stats(*month_range(dk.year - 1, dk.month)).get(key)]                      # 전년 동월 일평균
        vals = [x[0] for x in (stats(*month_range(dk.year - y, dk.month)).get(key) for y in range(1, 6)) if x]
        refs.append((sum(vals) / len(vals), 0) if vals else None)                         # 평년 동월(직전 5개년)
        cmp = []
        for lb, ref in zip(labels, refs):
            if ref and ref[0]:
                diff = cur[0] - ref[0]
                cmp.append({"label": lb, "diff": round(diff), "pct": round(diff / ref[0] * 100, 1)})
            else:
                cmp.append({"label": lb, "diff": None, "pct": None})
        cards.append({"key": key, "title": title, "price": round(cur[0]), "cnt": int(cur[1]), "date": dk.isoformat(), "cmp": cmp})
    return {"date": target.isoformat(), "cards": cards, "cur": stats(target, target), "target": target, "diag": diag}


def weekly_volume(vol_fn, defs):
    """최근 완료 주(월~일) 경락두수 + 전주 / 전년 동주 대비."""
    end = TODAY - dt.timedelta(days=TODAY.weekday() + 1)
    start = end - dt.timedelta(days=6)
    cur = vol_fn(start, end)
    prev = vol_fn(start - dt.timedelta(days=7), end - dt.timedelta(days=7))
    ly = vol_fn(start - dt.timedelta(days=364), end - dt.timedelta(days=364))
    if not any(cur.values()):
        return {}

    def cmp(v, ref, label):
        if ref:
            return {"label": label, "diff": round(v - ref), "pct": round((v - ref) / ref * 100, 1)}
        return {"label": label, "diff": None, "pct": None}
    items = [{"title": t, "value": int(cur[k]), "unit": "두", "cmp": [cmp(cur[k], prev[k], "전주 대비"), cmp(cur[k], ly[k], "전년 동주 대비")]} for k, t in defs]
    return {"label": f"{start.month}/{start.day}~{end.month}/{end.day}", "items": items}


def update_hist(path, day_fn, need, stats, key, ver=None):
    """일별 값 이력 누적. 최근 5일은 매번 다시 조회하되 '집계 중'인 날은 저장하지 않고(이미 저장된 불완전 값은 삭제),
    호출 상한(HIST_CAP)까지 최근일부터 채우고 남은 과거는 다음 실행에서 이어서 채움. ver 가 다르면 이전 이력은 버림."""
    H = load(path, {"rows": {}, "empty": []})
    if ver is not None and H.get("ver") != ver:
        H = {"rows": {}, "empty": []}
    rows, empty = H.get("rows", {}), set(H.get("empty", []))
    d, start, stopped, c0 = TODAY, TODAY - dt.timedelta(days=BACKFILL), None, CALLS
    while d >= start:
        iso = d.isoformat()
        recent = (TODAY - d).days <= 4
        if d.weekday() != 6 and (recent or (iso not in rows and iso not in empty)):
            if CALLS - c0 + need > HIST_CAP:
                stopped = iso
                break
            try:
                v = day_fn(d)
            except Exception as e:
                stopped = f"{iso} ERROR {e}"
                break
            if v and recent and not complete_day(stats, key, d):
                rows.pop(iso, None)
            elif v:
                rows[iso] = v
            elif not recent:
                empty.add(iso)
        d -= dt.timedelta(days=1)
    cut = (TODAY - dt.timedelta(days=KEEP_DAYS)).isoformat()
    rows = {k: v for k, v in rows.items() if k >= cut}
    out = {"rows": rows, "empty": sorted(x for x in empty if x >= cut)}
    if ver is not None:
        out["ver"] = ver
    json.dump(out, open(path, "w", encoding="utf-8"), ensure_ascii=False)
    return rows, stopped


def pig_day(d):
    s = pig_stats(d, d).get("nat")
    return round(s[0]) if s else None


def cattle_day(d):
    st = cattle_stats(d, d)
    v = {k: round(st.get(f"{k}_nat")[0]) for k in ("cow", "steer") if st.get(f"{k}_nat")}
    return v or None


def fetch_region(cfgkey, target, breed_filter=None):
    b = CFG[cfgkey]
    if not _key():
        return None
    for back in range(5):
        dd = target - dt.timedelta(days=back)
        items = []
        for fmt_ in ("%Y%m%d", "%Y-%m-%d"):                 # 가이드 예시가 서비스별로 달라 둘 다 시도
            try:
                items, _ = ekape(b["op"], baseYmd=dd.strftime(fmt_))
            except RuntimeError as e:
                if not is_nodata(e):
                    raise
            if items:
                break
        if breed_filter:
            f = [i for i in items if breed_filter in i.get("judgeBreedNm", "")]
            items = f or items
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


# ---------- 가금(육계·계란 등): 설정 기반 수집 ----------
_pcache = {}


def fetch_poultry():
    """config.json 의 poultry 항목(op, params, date_field, value_field, filter)대로 수집. 값은 원본 그대로 저장(나누기·소수점은 표시 단계에서)."""
    out, st = {}, {}
    if not _key():
        return None, st
    for sdef in CFG.get("poultry", []):
        if not sdef.get("op"):
            continue
        try:
            ck = (sdef["op"], tuple(sorted(sdef.get("params", {}).items())), BACKFILL)
            if ck not in _pcache:
                rows, cur = [], TODAY - dt.timedelta(days=BACKFILL)
                while cur <= TODAY:
                    end = min(cur + dt.timedelta(days=int(sdef.get("chunk_days", 92)) - 1), TODAY)
                    page = 1
                    while True:
                        items, total = ekape(sdef["op"], startYmd=cur.strftime("%Y%m%d"), endYmd=end.strftime("%Y%m%d"),
                                             numOfRows=1000, pageNo=page, **sdef.get("params", {}))
                        rows += items
                        if page * 1000 >= total or not items:
                            break
                        page += 1
                    cur = end + dt.timedelta(days=1)
                _pcache[ck] = rows
            rows = _pcache[ck]
            flt = sdef.get("filter", {})
            ser = {}
            for r in rows:
                if all(r.get(k) == v for k, v in flt.items()):
                    v = num(r.get(sdef["value_field"]))
                    if v:
                        ser[norm_date(r[sdef["date_field"]])] = v
            out[sdef["key"]] = ser
            if ser:
                st[sdef["key"]] = "ok(%d일)" % len(ser)
            elif not rows:
                st[sdef["key"]] = "빈 응답"
            else:
                seen = {k: sorted({r.get(k, "") for r in rows}) for k in flt}
                st[sdef["key"]] = "데이터 없음. filter=%s 응답에 나온 값=%s, 응답 필드=%s" % (flt, seen, sorted(rows[0].keys()))
        except Exception as e:
            st[sdef["key"]] = f"ERROR {e}"
    return out, st


def series_cards(series, defs):
    """일별 시계열(dict iso->원본값)로 현재가 + 4가지 비교 카드 생성. divisor/digits 적용."""
    cards = []
    for sdef in defs:
        div = float(sdef.get("divisor", 1) or 1)
        dg = int(sdef.get("digits", 0))
        s = {k: v / div for k, v in (series.get(sdef["key"]) or {}).items()}
        if not s:
            continue
        last = max(s); d = dt.date.fromisoformat(last); price = s[last]

        def avg_range(a, b):
            v = [x for k, x in s.items() if a.isoformat() <= k <= b.isoformat()]
            return sum(v) / len(v) if v else None
        mon = d - dt.timedelta(days=d.weekday() + 7)
        refs = [s.get((d - dt.timedelta(days=7)).isoformat()), avg_range(mon, mon + dt.timedelta(days=6))]
        a, z = month_range(d.year - 1, d.month); refs.append(avg_range(a, z))
        vals = [avg_range(*month_range(d.year - y, d.month)) for y in range(1, 6)]
        vals = [v for v in vals if v]
        refs.append(sum(vals) / len(vals) if vals else None)
        labels = ["전주 동요일 대비", "전주 일평균 대비", "전년 동월 일평균 대비", "평년 동월 일평균 대비"]
        cmp = [{"label": lb, "diff": round(price - r, dg), "pct": round((price - r) / r * 100, 1)} if r else {"label": lb, "diff": None, "pct": None}
               for lb, r in zip(labels, refs)]
        cards.append({"key": sdef["key"], "title": sdef.get("label", sdef["key"]), "unit": sdef.get("unit", "원"), "digits": dg,
                      "price": round(price, dg), "date": last, "cmp": cmp})
    return cards


# ---------- 질병 (농림축산식품 공공데이터포털: data.mafra.go.kr) ----------
MAFRA_BASE = "http://211.237.50.150:7080/openapi"
SIDO = [("서울", "서울"), ("부산", "부산"), ("대구", "대구"), ("인천", "인천"), ("광주", "광주"), ("대전", "대전"), ("울산", "울산"), ("세종", "세종"),
        ("경기", "경기"), ("강원", "강원"), ("충청북", "충북"), ("충청남", "충남"), ("전라북", "전북"), ("전북", "전북"), ("전라남", "전남"),
        ("경상북", "경북"), ("경상남", "경남"), ("제주", "제주")]


def sido_of(addr):
    for k, v in SIDO:
        if addr.startswith(k):
            return v
    return "기타"


def mafra(service, start, end, **params):
    key = os.environ.get("MAFRA_API_KEY", "").strip()
    q = ("?" + urllib.parse.urlencode(params)) if params else ""
    raw = get(f"{MAFRA_BASE}/{key}/xml/{service}/{start}/{end}{q}")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        raise RuntimeError("XML 아님: " + raw[:200].decode("utf-8", "ignore"))
    code = root.findtext(".//code") or root.findtext(".//CODE") or ""
    if code.startswith(("ERROR", "INFO-1")) or code in ("INFO-100",):
        raise RuntimeError("MAFRA %s %s" % (code, root.findtext(".//message") or ""))
    rows = [{c.tag: (c.text or "").strip() for c in r} for r in root.iter("row")]
    total = num(root.findtext(".//totalCnt"))
    return rows, int(total) if total is not None else len(rows)


DISEASE_SVC = "Grid_20151204000000000316_1"   # 가축질병발생정보 (건별)
STATS_SVC = "Grid_20220621000000000615_1"     # 질병발생 통계 (월별, 시도별) - 명세 미확인, 실패해도 무시

# 항상 화면에 표시할 핵심 질병(발생 기록이 없어도 표시). 순서 중요: 아프리카돼지열병을 돼지열병보다 먼저 검사
CORE = [("구제역", ("구제역",)),
        ("아프리카돼지열병", ("아프리카돼지열병", "ASF")),
        ("고병원성 AI", ("조류인플루엔자", "HPAI")),
        ("럼피스킨", ("럼피스킨",)),
        ("돼지열병", ("돼지열병",)),
        ("PRRS", ("PRRS", "생식기호흡기")),
        ("PED", ("PED", "유행성설사"))]


def canon(name):
    n = (name or "").replace(" ", "")
    for c, al in CORE:
        if any(a in n for a in al):
            return c
    return name or "기타"


def fetch_outbreaks():
    """건별 발생정보에서 최근 3년분을 가져와 질병별 월별 건수 / 시도별 건수 / 최근 목록 / 마지막 발생일로 요약. 농장명은 저장하지 않음."""
    if not os.environ.get("MAFRA_API_KEY", "").strip():
        return None
    first, total = mafra(DISEASE_SVC, 1, 1)
    if total == 0:
        return {}
    cutoff = (TODAY - dt.timedelta(days=1100)).isoformat()

    def dates(rs):
        return [norm_date(r.get("OCCRRNC_DE", "")) for r in rs if r.get("OCCRRNC_DE")]
    head, _ = mafra(DISEASE_SVC, 1, min(1000, total))
    tail_start = max(1, total - 999)
    tail, _ = mafra(DISEASE_SVC, tail_start, total)
    newest_at_end = (max(dates(tail) or [""]) >= max(dates(head) or [""]))   # 정렬 방향 자동 판별
    rows = list(tail if newest_at_end else head)
    pos = tail_start if newest_at_end else 1
    for _ in range(20):
        if min(dates(rows[-1000:]) or [cutoff]) < cutoff:
            break
        if newest_at_end:
            if pos <= 1:
                break
            ns = max(1, pos - 1000); chunk, _ = mafra(DISEASE_SVC, ns, pos - 1); pos = ns
        else:
            ne = pos + 1000
            if ne > total:
                break
            chunk, _ = mafra(DISEASE_SVC, ne, min(ne + 999, total)); pos = ne
        rows += chunk
    recs = []
    for r in rows:
        d = norm_date(r.get("OCCRRNC_DE", "")) if r.get("OCCRRNC_DE") else ""
        if not d or d < cutoff:
            continue
        addr = r.get("FARM_LOCPLC", "")
        parts = addr.split()
        recs.append({"date": d, "disease": canon(r.get("LKNTS_NM", "")), "raw": r.get("LKNTS_NM", ""), "species": r.get("LVSTCKSPC_NM", ""),
                     "sido": sido_of(addr), "sigungu": " ".join(parts[:2]) if parts else "", "cnt": int(num(r.get("OCCRRNC_LVSTCKCNT")) or 0)})
    recs.sort(key=lambda x: x["date"], reverse=True)
    d30, d90, d365 = [(TODAY - dt.timedelta(days=n)).isoformat() for n in (30, 90, 365)]
    monthly, sido, last_seen, counts, recent_by = {}, {}, {}, {}, {}
    for c, _ in CORE:
        monthly[c] = {}
    for x in recs:
        ds = x["disease"]
        monthly.setdefault(ds, {}).setdefault(x["date"][:7], 0)
        monthly[ds][x["date"][:7]] += 1
        last_seen.setdefault(ds, x["date"])          # recs 는 최신순이므로 처음 만난 값이 마지막 발생일
        c = counts.setdefault(ds, {"d30": 0, "d90": 0, "d365": 0})
        if x["date"] >= d30: c["d30"] += 1
        if x["date"] >= d90: c["d90"] += 1
        if x["date"] >= d365: c["d365"] += 1
        if x["date"] >= d90:
            sido.setdefault(ds, {}).setdefault(x["sido"], 0)
            sido[ds][x["sido"]] += 1
        lst = recent_by.setdefault(ds, [])
        if len(lst) < 15:
            lst.append({k: x[k] for k in ("date", "raw", "species", "sido", "sigungu", "cnt")})
    return {"latest": recs[0]["date"] if recs else "", "total_in_api": total, "core": [c for c, _ in CORE],
            "monthly": monthly, "sido90": sido, "last_seen": last_seen, "counts": counts, "recent_by": recent_by, "window_days": 1100}


def fetch_disease_stats():
    """월별·시도별 공식 통계(발생농가 건수). 연 마감 통계라 최근 월은 비어 있을 수 있음. (서비스 ID·필드명은 미확인)"""
    if not os.environ.get("MAFRA_API_KEY", "").strip():
        return None
    out, y, m = {}, TODAY.year, TODAY.month
    got = 0
    for _ in range(24):
        ym = f"{y}{m:02d}"
        try:
            rows, _ = mafra(STATS_SVC, 1, 1000, QRANT_COMPT_MT=ym)
        except RuntimeError as e:
            if "INFO-200" in str(e):
                rows = []
            else:
                raise
        for r in rows:
            n = int(num(r.get("OCCRRNC_FRMHS_CNT")) or 0)
            nm = canon(r.get("DISE_CD_NM", ""))
            out.setdefault(nm, {}).setdefault(ym, 0)
            out[nm][ym] += n
        got += len(rows)
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return {"monthly_farms": out, "rows": got}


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
    pc_load()

    # 가금 설정 버전이 바뀌면(필터·단위 수정 등) 이전 가금 이력은 오염됐을 수 있으므로 비우고 다시 수집
    pv = int(CFG.get("poultry_version", 1))
    if hist.get("_poultry_ver") != pv:
        for k in [k for k in hist if k.startswith("poultry:")]:
            hist.pop(k, None)
            real.discard(k)
        hist["_poultry_ver"] = pv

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

    # --- 가금(육계·계란 등) ---
    try:
        pser, pst = fetch_poultry()
        if pser is None:
            status["poultry"] = "skip(키 없음)"
        elif not any(x.get("op") for x in CFG.get("poultry", [])):
            status["poultry"] = "skip(config.json 의 poultry 미설정)"
        else:
            for k, v in pser.items():
                merge("poultry:" + k, v)
            for k, v in pst.items():
                status["poultry:" + k] = v
    except Exception as e:
        status["poultry"] = f"ERROR {e}"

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

    if _key():
        # --- 돼지: 경락가격 카드 + 등급별 + 이력 + 주간 두수 + 권역 ---
        target = None
        try:
            pc = make_cards(pig_stats, PIG_CARDS, "total")
            if not pc:
                status["pig_cards"] = "최근 10일 데이터 없음 - 이전 값 유지"
            else:
                target = pc["target"]
                out["pig"]["cards"] = pc["cards"]; out["pig"]["card_date"] = pc["date"]
                out["pig"]["grades"] = pc["cur"]["grades"]; out["pig"]["grade_date"] = pc["date"]
                status["pig_cards"] = "ok(" + pc["date"] + ")"
                status["pig_days"] = pc["diag"]
                status["pig_check"] = pig_check(target)
        except Exception as e:
            status["pig_cards"] = f"ERROR {e}"
        try:
            rows, stopped = update_hist(DATA / "pig_nat.json", pig_day, 6, pig_stats, "total", ver=PIG_VER)
            if rows:
                out["pig"]["trend"] = {"nat": {"label": "전국(등외·제주 제외)", "series": sorted(rows.items())}}
                out["pig"].pop("nat_series", None)
            status["pig_history"] = "ok(%d일)" % len(rows) + (f" · 호출상한으로 중단: {stopped} 이전은 다음 실행에서 이어서 채움" if stopped else "")
        except Exception as e:
            status["pig_history"] = f"ERROR {e}"
        try:
            v = weekly_volume(pig_volume, PIG_VOL)
            if v:
                out["pig"]["volume"] = v
            status["pig_volume"] = "ok" if v else "데이터 없음"
        except Exception as e:
            status["pig_volume"] = f"ERROR {e}"
        try:
            rg = fetch_region("pig_region", target or TODAY)
            if rg:
                out["pig"]["regions"] = rg
            status["pig_region"] = "ok" if rg else "데이터 없음 - 이전 값 유지"
        except Exception as e:
            status["pig_region"] = f"ERROR {e}"

        # --- 한우 ---
        out.setdefault("cattle", {})
        try:
            cc = make_cards(cattle_stats, CATTLE_CARDS, "steer_nat")
            if cc:
                out["cattle"]["cards"] = cc["cards"]; out["cattle"]["card_date"] = cc["date"]
                status["cattle_days"] = cc["diag"]
                try:
                    status["cattle_check"] = cattle_check(cc["target"])
                except Exception as e:
                    status["cattle_check"] = f"ERROR {e}"
            status["cattle_cards"] = ("ok(" + cc["date"] + ")") if cc else "최근 10일 데이터 없음 - 이전 값 유지"
        except Exception as e:
            status["cattle_cards"] = f"ERROR {e}"
        try:
            rows, stopped = update_hist(DATA / "cattle_hist.json", cattle_day, 3, cattle_stats, "steer_nat", ver=CAT_VER)
            if rows:
                out["cattle"]["trend"] = {
                    "steer": {"label": "전국 거세(결함·등외 제외)", "series": sorted((d, v["steer"]) for d, v in rows.items() if "steer" in v)},
                    "cow": {"label": "전국 암소(결함·등외 제외)", "series": sorted((d, v["cow"]) for d, v in rows.items() if "cow" in v)}}
            status["cattle_history"] = "ok(%d일)" % len(rows) + (f" · 호출상한으로 중단: {stopped} 이전은 다음 실행에서 이어서 채움" if stopped else "")
        except Exception as e:
            status["cattle_history"] = f"ERROR {e}"
        try:
            v = weekly_volume(cattle_volume, CATTLE_VOL)
            if v:
                out["cattle"]["volume"] = v
            status["cattle_volume"] = "ok" if v else "데이터 없음"
        except Exception as e:
            status["cattle_volume"] = f"ERROR {e}"
        try:
            rg = fetch_region("cattle_region", target or TODAY, "한우")
            if rg:
                out["cattle"]["regions"] = rg
            status["cattle_region"] = "ok" if rg else "데이터 없음 - 이전 값 유지"
        except Exception as e:
            status["cattle_region"] = f"ERROR {e}"
        status["grade_names_seen"] = {k: sorted(v) for k, v in GRADE_NAMES_SEEN.items()}
        status["api_calls"] = CALLS
        try:
            pc_save()
        except Exception as e:
            status["pig_cache"] = f"ERROR {e}"
    else:
        status["pig_cards"] = "skip(DATA_GO_KR_KEY 없음)"

    # --- 가금 카드 ---
    pdefs = [x for x in CFG.get("poultry", []) if x.get("op")]
    pseries = {x["key"]: hist.get("poultry:" + x["key"], {}) for x in pdefs}
    cards = series_cards(pseries, pdefs) if pdefs else []
    if cards:
        sr = {}
        for x in pdefs:
            if pseries.get(x["key"]):
                div = float(x.get("divisor", 1) or 1); dg = int(x.get("digits", 0))
                sr[x["key"]] = {"label": x.get("label", x["key"]), "digits": dg,
                                "series": [(d, round(v / div, dg + 1)) for d, v in sorted(pseries[x["key"]].items())[-400:]]}
        out["poultry"] = {"cards": cards, "series": sr}

    # --- 질병 ---
    try:
        ob = fetch_outbreaks()
        if ob is None:
            status["disease_cases"] = "skip(MAFRA_API_KEY 없음)"
        elif not ob:
            status["disease_cases"] = "데이터 없음(INFO-200 등)"
        else:
            out["disease"] = ob
            status["disease_cases"] = "ok(최신 발생일 %s, 전체 %s건 중 최근 3년분)" % (ob["latest"], ob["total_in_api"])
            status["disease_last_seen"] = ob["last_seen"]
    except Exception as e:
        status["disease_cases"] = f"ERROR {e}"
    try:
        ds = fetch_disease_stats()
        if ds is None:
            status["disease_stats"] = "skip(MAFRA_API_KEY 없음)"
        elif ds["rows"]:
            out["disease_stats"] = ds
            status["disease_stats"] = "ok(%d행)" % ds["rows"]
        else:
            status["disease_stats"] = "최근 24개월 데이터 없음(연 마감 통계일 수 있음)"
    except Exception as e:
        status["disease_stats"] = f"ERROR {e}"

    sample = []
    if not out["pig"].get("cards") and "pig" not in real:
        sample.append("돈가")
    if "fx" in real:
        out["fx"] = {"series": ser("fx")}
    else:
        sample.append("환율")
    if not all(k in real for k in YAHOO):
        sample.append("CBOT")
    for k, lbl, unit in (("corn", "옥수수", "¢/bu"), ("wheat", "소맥", "¢/bu"), ("soymeal", "대두박", "$/st")):
        if k in real:
            out.setdefault("cbot", {})[k] = {"label": lbl, "unit": unit, "series": ser(k)}

    # --- 뉴스: 설정에 있는 주제만 유지(예전 주제 키는 정리), 수집 실패 시 이전 기사 유지 ---
    news, oldn = {}, old.get("news", {}) if isinstance(old.get("news"), dict) else {}
    got = 0
    for name, q in CFG["news_queries"].items():
        try:
            news[name] = fetch_news(q); got += 1
        except Exception as e:
            status["news:" + name] = f"ERROR {e}"
            news[name] = oldn.get(name, [])
    if got:
        out["news"] = news
    else:
        sample.append("뉴스")

    out["sample_sections"] = sample
    out["updated"] = dt.datetime.now(KST).strftime("%Y-%m-%dT%H:%M")
    json.dump(out, open(DATA / "data.json", "w", encoding="utf-8"), ensure_ascii=False)
    print(json.dumps(status, ensure_ascii=False, indent=1))
    print("sample sections:", sample)


if __name__ == "__main__":
    main()
