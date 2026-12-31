# 양돈 인사이트 대시보드

## 구성
- `index.html` — 화면 (휴대폰/PC 반응형, 설치형 웹앱)
- `data/data.json` — 화면이 읽는 데이터 (자동 갱신)
- `data/outbreaks.json` — 질병 발생 기록 (팀이 직접 수정)
- `data/checklist.json` — 월별 방역·환기·안전 점검 (초안, 검수 후 사용)
- `scripts/fetch_data.py`, `scripts/config.json` — 데이터 수집
- `.github/workflows/update.yml` — 매일 자동 실행

## 로컬에서 먼저 보기
```
python -m http.server 8000
```
브라우저에서 http://localhost:8000 (index.html 을 더블클릭하면 데이터가 안 열립니다)

## 배포 순서
1. GitHub 저장소 생성 후 이 폴더 전체 업로드 (회사 GitHub 정책 확인)
2. 키 발급: 공공데이터포털(축산물등급판정정보 활용신청), 한국은행 ECOS
3. Settings → Secrets and variables → Actions 에 `DATA_GO_KR_KEY`, `ECOS_KEY` 등록 (코드/페이지에 키를 넣지 마세요)
4. `scripts/config.json` 에 활용가이드의 요청주소·필드명 기입
5. Actions → Update data → Run workflow (backfill_days=365 로 과거 데이터 채우기)
6. Settings → Pages → Branch: main / root 로 게시
7. 비공개 게시(저장소 접근 권한자만)는 GitHub Enterprise Cloud 조직의 비공개/내부 저장소에서만 가능합니다.

## 설치/위젯
- 휴대폰: 브라우저 공유 메뉴 → 홈 화면에 추가 (iOS/Android 모두 아이콘 형태; 실제 위젯은 불가)
- PC(Edge): ... → 앱 → 이 사이트를 앱으로 설치 → 작업 표시줄 고정, 사이드바 고정 가능
