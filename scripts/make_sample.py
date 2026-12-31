"""샘플 데이터 생성 (화면 확인용). 실제 수집이 시작되면 fetch_data.py 가 덮어씁니다."""
import json, random, datetime as dt, math
from pathlib import Path
random.seed(7)
D = Path(__file__).resolve().parent.parent / "data"
end = dt.date.today(); start = end - dt.timedelta(days=800)

def walk(base, vol, seas=0):
    out=[]; v=base; d=start
    while d<=end:
        if d.weekday()<5:
            v += random.gauss(0, vol) + seas*math.sin((d.timetuple().tm_yday-120)/365*2*math.pi)*0.1
            out.append([d.isoformat(), round(v,1)])
        d+=dt.timedelta(days=1)
    return out

pig=walk(5300,45,40)
hist={"pig":dict(pig),"fx":dict(walk(1380,4)),"corn":dict(walk(445,2.5)),"wheat":dict(walk(560,4)),"soymeal":dict(walk(310,2)),"_real":[]}
json.dump(hist,open(D/"history.json","w"),ensure_ascii=False)
grades=[["1+등급",5990,1830],["1등급",5870,5240],["2등급",5410,2650],["등외",4630,410]]
data={"sample_sections":["돈가","등급별/권역별","환율","CBOT","뉴스"],"updated":dt.datetime.now().isoformat(timespec="minutes"),
 "pig":{"series":pig,"grades":[{"name":g[0],"price":g[1],"cnt":g[2]} for g in grades],"grade_date":end.isoformat(),
        "regions":[{"name":n,"price":p,"cnt":c} for n,p,c in [["수도권",5880,1900],["중부권",5860,700],["호남권",5840,500],["영남권",5830,3100],["제주",5990,160]]]},
 "fx":{"series":list(hist["fx"].items())},
 "cbot":{"corn":{"label":"옥수수","unit":"¢/bu","series":list(hist["corn"].items())},
         "wheat":{"label":"소맥","unit":"¢/bu","series":list(hist["wheat"].items())},
         "soymeal":{"label":"대두박","unit":"$/st","series":list(hist["soymeal"].items())}},
 "news":{k:[{"title":f"[샘플] {k} 관련 기사 제목 예시 {i+1}","link":"#","source":"샘플","date":end.isoformat()} for i in range(3)]
         for k in ["ASF 국내","ASF 해외","구제역","PED","PRRS"]}}
json.dump(data,open(D/"data.json","w"),ensure_ascii=False)
json.dump({"note":"뉴스 확인 후 팀에서 직접 추가하는 목록입니다. (샘플)","items":[
 {"date":"2026-11-05","disease":"ASF","region":"경기 (샘플)","scope":"국내","note":"샘플 데이터"},
 {"date":"2026-11-20","disease":"PRRS","region":"충남 (샘플)","scope":"국내","note":"샘플 데이터"},
 {"date":"2026-12-02","disease":"PED","region":"전북 (샘플)","scope":"국내","note":"샘플 데이터"},
 {"date":"2026-12-10","disease":"ASF","region":"강원 (샘플)","scope":"국내","note":"샘플 데이터"}]},
 open(D/"outbreaks.json","w"),ensure_ascii=False,indent=1)
