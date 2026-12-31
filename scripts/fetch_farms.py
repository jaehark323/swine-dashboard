"""축종별 농장수·사육두수 수집 (농림축산식품부 '사육규모별 농장 통계 데이터 제공')
 - 환경변수 MAFRA_API_KEY (data.mafra.go.kr 인증키) 필요
 - 읍면동 단위 행을 시도/시군구로 합산해 data/farms.json 에 저장 (농장명·세부 위치는 저장하지 않음)
 - 월 1회 스냅샷을 data/farms_hist.json 에 누적 → 시간이 지나면 변화를 표시
"""
import os, sys, json, time, datetime as dt, urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
BASE = "http://211.237.50.150:7080/openapi"
SVC = "Grid_20220823000000000637_1"
PAGE = 1000
MAX_PAGES = int(os.environ.get("MAX_PAGES", "300") or 300)
KST = dt.timezone(dt.timedelta(hours=9))
NOW = dt.datetime.now(KST)

ORDER = ["돼지", "소", "한우", "젖소", "육우", "닭", "산란계", "육계", "오리", "염소", "사슴", "말", "개"]

def get(url, timeout=60, tries=3):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 farm-dashboard"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:
            last = e
            time.sleep(2 * (i + 1))
    raise RuntimeError(f"요청 실패: {last}")

def num(x):
    try:
        return float(str(x).replace(",", "").strip())
    except Exception:
        return 0.0

def sido_short(s):
    s = (s or "").strip()
    for k, v in (("서울", "서울"), ("부산", "부산"), ("대구", "대구"), ("인천", "인천"), ("광주", "광주"), ("대전", "대전"),
                 ("울산", "울산"), ("세종", "세종"), ("경기", "경기"), ("강원", "강원"), ("충청북", "충북"), ("충북", "충북"),
                 ("충청남", "충남"), ("충남", "충남"), ("전라북", "전북"), ("전북", "전북"), ("전라남", "전남"), ("전남", "전남"),
                 ("경상북", "경북"), ("경북", "경북"), ("경상남", "경남"), ("경남", "경남"), ("제주", "제주")):
        if s.startswith(k):
            return v
    return s or "기타"

def call(key, start, end):
    raw = get(f"{BASE}/{key}/xml/{SVC}/{start}/{end}")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        raise RuntimeError("XML 아님: " + raw[:200].decode("utf-8", "ignore"))
    code = (root.findtext(".//code") or "").strip()
    msg = (root.findtext(".//message") or "").strip()
    if code in ("INFO-200", "ERROR-331"):          # 데이터 없음/범위 밖 = 끝
        return [], code
    if code.startswith("ERROR") or code == "INFO-100":
        raise RuntimeError(f"{code} {msg}")
    rows = [{c.tag: (c.text or "").strip() for c in r} for r in root.iter("row")]
    return rows, code

def main():
    key = os.environ.get("MAFRA_API_KEY", "").strip()
    if not key:
        print("RESULT: skip (MAFRA_API_KEY 없음)")
        return 0

    agg = {}        # 축종 -> {"farms","heads","sido":{},"sig":{}}
    n_rows, sig_prev, start = 0, None, 1
    for page in range(MAX_PAGES):
        rows, code = call(key, start, start + PAGE - 1)
        if not rows:
            break
        sig = (rows[0].get("ROW_NUM"), rows[0].get("EMD_NM"), rows[-1].get("ROW_NUM"), rows[-1].get("EMD_NM"))
        if sig == sig_prev:
            print("WARN: 같은 페이지가 반복되어 중단합니다(API가 범위를 무시하는 것으로 보임).")
            break
        sig_prev = sig
        for r in rows:
            sp = r.get("LVSTCK_NM", "").strip() or "기타"
            farms, heads = num(r.get("FARM_CO")), num(r.get("BRD_HEAD_QY"))
            sd, sg = sido_short(r.get("CTPRVN_NM")), (r.get("SIGUNGU_NM") or "").strip()
            a = agg.setdefault(sp, {"farms": 0, "heads": 0, "sido": {}, "sig": {}})
            a["farms"] += farms; a["heads"] += heads
            x = a["sido"].setdefault(sd, [0, 0]); x[0] += farms; x[1] += heads
            y = a["sig"].setdefault(f"{sd} {sg}", [0, 0]); y[0] += farms; y[1] += heads
        n_rows += len(rows)
        if len(rows) < PAGE:
            break
        start += PAGE
    else:
        print(f"WARN: MAX_PAGES({MAX_PAGES})에 도달해 일부만 집계했을 수 있습니다.")

    if not agg:
        print("RESULT: 데이터 없음 (키 권한/IP 제한 또는 공개 데이터 없음 가능)")
        return 1

    order = [s for s in ORDER if s in agg] + sorted(s for s in agg if s not in ORDER)
    species = {}
    for sp in order:
        a = agg[sp]
        species[sp] = {
            "farms": int(a["farms"]), "heads": int(a["heads"]),
            "sido": [{"name": k, "farms": int(v[0]), "heads": int(v[1])} for k, v in sorted(a["sido"].items(), key=lambda kv: -kv[1][1])],
            "sigungu_top": [{"name": k, "farms": int(v[0]), "heads": int(v[1])} for k, v in sorted(a["sig"].items(), key=lambda kv: -kv[1][1])[:15]],
        }

    # 월 1회 스냅샷 누적 + 직전 스냅샷 대비
    hp = DATA / "farms_hist.json"
    try:
        H = json.load(open(hp, encoding="utf-8"))
    except Exception:
        H = {"snapshots": []}
    ym = NOW.strftime("%Y-%m")
    snaps = [s for s in H["snapshots"] if s["date"][:7] != ym]
    prev = snaps[-1] if snaps else None
    snaps.append({"date": NOW.strftime("%Y-%m-%d"), "species": {s: {"farms": v["farms"], "heads": v["heads"]} for s, v in species.items()}})
    H["snapshots"] = snaps[-36:]
    json.dump(H, open(hp, "w", encoding="utf-8"), ensure_ascii=False)

    out = {"updated": NOW.strftime("%Y-%m-%dT%H:%M"), "rows": n_rows, "order": order, "species": species, "prev": prev}
    json.dump(out, open(DATA / "farms.json", "w", encoding="utf-8"), ensure_ascii=False)
    print("RESULT: ok rows=%d" % n_rows)
    for s in order:
        print("  %s: 농장 %s, 두수 %s" % (s, f"{species[s]['farms']:,}", f"{species[s]['heads']:,}"))
    return 0

if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        print("RESULT: ERROR", e)
        sys.exit(1)
