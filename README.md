# 축산 인사이트 대시보드 (돼지·한우·육계·계란·사료·질병)

## 시크릿(Settings → Secrets and variables → Actions)
| 이름 | 용도 | 발급처 |
|---|---|---|
| DATA_GO_KR_KEY | 축산물 경락가격(돼지·한우), 가금 가격 | 공공데이터포털(data.go.kr) |
| ECOS_KEY | 원/달러 환율 | 한국은행 ECOS |
| MAFRA_API_KEY | 국내 질병 발생(건별·월별) | 농림축산식품 공공데이터 포털(data.mafra.go.kr) — 회원가입 시 인증키 자동발급, API별 사용신청 필요 |

## 갱신된 파일을 덮어쓴 뒤
1. `.github/workflows/update.yml` 에 `MAFRA_API_KEY` 줄이 있는지 확인 (없으면 env 목록에 추가)
2. Actions → Update data → Run workflow (backfill_days = 365)
3. 이력(일별 추이)은 하루 호출 한도 때문에 여러 번에 나누어 채워질 수 있음 → 로그에 "호출상한으로 중단"이 나오면 다음 날 자동 실행(또는 수동 재실행)으로 이어서 채움

## 육계·계란 연결
공공데이터포털에서 `축산물품질평가원_가금산물 일일거래가격정보` 활용신청 → 가이드의 오퍼레이션 주소(op)와 응답 필드명을 `scripts/config.json` 의 `poultry` 배열에 채움.

## 질병 데이터 주의
- 건별 발생정보(Grid_20151204000000000316_1)는 갱신이 늦을 수 있음(화면에 '자료 최신 발생일'을 표시). 실제 상황은 KAHIS/뉴스로 확인.
- 농장명·농장 주소는 저장하지 않고 시도/시군 단위로만 표시.
- 로그 확인: `disease_cases`, `disease_stats` 항목.

## 로컬 확인
python -m http.server 8000 → http://localhost:8000
