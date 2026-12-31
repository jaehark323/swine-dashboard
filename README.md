# 양돈 인사이트 대시보드

## 구성
- `index.html` — 화면 (휴대폰/PC 반응형, 설치형 웹앱)
- `data/data.json`, `data/history.json` — 화면이 읽는 데이터 (자동 갱신)
- `data/outbreaks.json` — 질병 발생 기록 (팀이 직접 수정)
- `data/checklist.json` — 월별 방역·환기·안전 점검 (초안, 검수 후 사용)
- `scripts/fetch_data.py`, `scripts/config.json` — 데이터 수집 (config.json 은 활용가이드 기준으로 이미 채워져 있음)
- `.github/workflows/update.yml` — 매일 07:30, 18:30(KST) 자동 실행

## 데이터 출처
| 항목 | 출처 |
|---|---|
| 돈육대표가격(일별), 등급별·권역별 경락가 | 축산물품질평가원 축산물등급판정정보 API (data.go.kr) |
| 원/달러 | 한국은행 ECOS API |
| CBOT 종가 | Stooq (비공식 무료 소스) |
| 뉴스 | Google News RSS (제목·링크만) |
| 날씨 | Open-Meteo (브라우저에서 직접 호출) |

## 배포 순서
1. GitHub 저장소 생성 후 이 폴더 전체 업로드 (`.github` 폴더 포함!)
2. Settings → Secrets and variables → Actions → New repository secret
   - `DATA_GO_KR_KEY` : 공공데이터포털 인증키 (Encoding/Decoding 모두 가능)
   - `ECOS_KEY` : 한국은행 인증키 (없으면 환율만 샘플로 남음)
3. 저장소 상단 **Actions** 탭 → 왼쪽 **Update data** → **Run workflow** → backfill_days = 365 → 실행
4. 실행이 끝나면 로그의 `Fetch data` 단계에서 항목별 결과 확인 (`ok` / `ERROR ...`)
5. Settings → Pages → Branch: main / root 로 게시
6. 비공개 게시(저장소 접근 권한자만)는 GitHub Enterprise Cloud 조직의 비공개/내부 저장소에서만 가능

## 문제 해결 (로그의 ERROR 메시지)
- `SERVICE_KEY_IS_NOT_REGISTERED_ERROR` : 키 오타/미승인. 승인 직후엔 수 시간 걸릴 수 있음
- `UNREGISTERED_IP_ERROR` : 키에 IP 제한이 걸려 있음 (GitHub 서버는 IP가 바뀜)
- `LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR` : 일 호출 한도(개발계정 1,000건) 초과
- `대표가격 구분값을 찾지 못함 ... [값들]` : 로그에 나온 값 중 대표가격에 해당하는 것을 `config.json` 의 `label_priority` 에 추가

## 로컬에서 보기
```
python -m http.server 8000
```
브라우저에서 http://localhost:8000 (index.html 더블클릭은 데이터가 안 열림)

## 설치/위젯
- 휴대폰: 브라우저 메뉴 → 홈 화면에 추가 (아이콘 형태; 실제 위젯은 불가)
- PC(Edge): ... → 앱 → 이 사이트를 앱으로 설치
