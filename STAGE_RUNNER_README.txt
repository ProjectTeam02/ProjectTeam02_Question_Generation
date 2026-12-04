경제 기초 1-1 ~ 1-5 공통 실행기 사용 안내
작성일: 2026-11-25

현재 정책: 보스 7문항·HP 6, 경제 기초 영역당 최소 19문항입니다.
아래 1~15절의 17문항 예시는 기존 모델 비교 실험 기록입니다.
최신 19문항 구성과 보스 두 문항 추가는 마지막 16절을 참고하세요.

1. 이번에 만드는 범위

경제 기초 영역 하나를 일반 4개와 보스 1개로 구성합니다.

  1-1 선택은 왜 필요할까?       모형 1문항 + 희소성 2문항
  1-2 선택의 진짜 비용         기회비용 2문항 + 매몰비용 1문항
  1-3 하나 더 선택한다면?       합리적 선택 1문항 + 한계적 사고 2문항
  1-4 행동을 바꾸는 조건       유인 3문항
  1-5 주말 계획 세우기         앞선 개념을 적용하는 보스 5문항

총 17문항입니다. 숫자나 수식을 사용하지 않는 정성 문항부터 생성합니다.
다음 영역도 같은 실행기에 다른 설정 파일을 전달해 확장합니다.

2. 먼저 알아둘 점

--prepare: 설정·근거·요청 파일만 준비합니다. API와 .env를 읽지 않습니다.
--demo: 고정 응답으로 연결 상태를 확인합니다. 실제 학습용 문제가 아닙니다.
--execute: .env의 실제 모델과 API 키를 사용합니다. 비용이 발생합니다.

명시적으로 --execute를 붙이지 않으면 유료 API를 호출하지 않습니다.
실행기는 문제를 DB에 저장하거나 앱에 공개하지 않습니다.

3. 작업 위치

PowerShell에서 아래 위치로 이동하세요.

Set-Location 'C:\Leren\content_generation\question_generator'

이미 설치된 .venv와 .env를 사용합니다. API 키는 명령어에 적을 필요가 없습니다.
키·내부 API 키·환경 파일 전체를 출력 파일에 복사하지 않습니다.

4. 실행 전에 준비 내용만 확인하기

.\.venv\Scripts\python.exe -m question_generation.stage_runner --prepare --run-dir run-results/topic-1-sonnet

준비 파일:
  run-results/topic-1-sonnet/prepared-manifest.json       5개 스테이지와 17개 출제 자리
  run-results/topic-1-sonnet/prepared-requests/           출제 요청 미리보기 17개
  run-results/topic-1-sonnet/source-provenance.json       실제 원문과 편집 요약의 출처 구분
  run-results/topic-1-sonnet/review.html                  준비 상태 확인 화면

prepared-requests는 준비 시점의 요청입니다.
실제 호출 직전에는 이미 통과한 문항을 중복 검사 목록에 추가해 요청을 다시 만듭니다.

5. 실제로 먼저 일반형·보스형 하나씩 생성하기

.\.venv\Scripts\python.exe -m question_generation.stage_runner --execute --run-dir run-results/topic-1-sonnet --slot 1-2-Q01 --slot 1-5-Q02

기회비용 일반형과 기회비용·매몰비용 상황의 보스형을 각각 생성합니다.
검증을 통과한 두 문항은 전체 17문항에 포함합니다.

생성 후 run-results/topic-1-sonnet/review.html을 브라우저로 열어 확인하세요.
정답·해설·선택지 피드백 보기 항목을 누르면 내용을 펼쳐 볼 수 있습니다.
전체 17문항이 아니라 선택한 두 문항만 생성했으므로 PARTIAL_FOR_REVIEW가 정상입니다.
미선택 구간에는 아직 생성하지 않았다는 안내가 표시됩니다.

6. 확인 후 남은 문항 이어서 생성하기

.\.venv\Scripts\python.exe -m question_generation.stage_runner --execute --resume --run-dir run-results/topic-1-sonnet

이미 성공한 문항은 다시 호출하지 않습니다.
앞서 실패한 문항도 자동 재시도하지 않고 기록을 남긴 채 건너뜁니다.
새로 실행할 작업 수를 제한하려면 --limit 2처럼 지정하세요.

특정 일반 스테이지만:
.\.venv\Scripts\python.exe -m question_generation.stage_runner --execute --resume --run-dir run-results/topic-1-sonnet --stage 1-3

보스만:
.\.venv\Scripts\python.exe -m question_generation.stage_runner --execute --resume --run-dir run-results/topic-1-sonnet --stage 1-5

실패 원인을 확인한 뒤 실패 문항을 명시적으로 다시 시도하려면:
.\.venv\Scripts\python.exe -m question_generation.stage_runner --execute --resume --retry-failed --run-dir run-results/topic-1-sonnet

초기 17개 자리 외 추가 시도는 전체 합계 최대 3회입니다.
--retry-failed는 다시 호출하므로 비용이 발생합니다. 성공한 문항은 이 옵션에서도 건너뜁니다.
내부 자동 수정과 HTTP 재시도는 모두 0회입니다.

7. 비용 제한의 의미

기본 설정:
  --max-cost-usd 2.0        이 실행 폴더의 누적 비용 중단 기준
  --call-reserve-usd 0.15   다음 모델 호출 전에 남겨둘 예상 여유 금액
  --max-output-tokens 4000  모델 호출 한 번의 출력 토큰 상한

문항 하나는 생성기·독립 풀이기·내용 검증기 순서로 호출합니다.
각 호출 전에 알려진 누적 비용과 여유 금액을 확인합니다.
실패한 호출도 제공자가 비용을 반환하면 합산합니다.
비용을 반환하지 않으면 전체 비용을 null로 기록하고 추가 호출을 중단합니다.

이 제한은 제공자가 보장하는 달러 단위 결제 상한이 아닙니다.
실제 호출 비용이 예약 금액보다 크면 그 호출 직후 멈추지만,
이미 진행한 호출의 비용이 예약 금액이나 중단 기준을 넘을 가능성은 있습니다.
OpenRouter 계정의 실제 사용량도 함께 확인하세요.

8. 중단 후 재개

동일 실행 폴더에서는 --resume을 사용하세요.
성공 문항, 시도 기록, 비용, 호출 중 상태를 state.json에 기록합니다.
완료 결과를 저장한 직후 중단됐다면 저장 결과를 재확인해 복구합니다.
설정·근거·모델·프롬프트·예산 정책이 바뀌면 기존 실행에 섞지 않고 재개를 거부합니다.

비용 불명, 호출 중 강제 종료 등으로 결제 여부가 불명확하면 자동 재개하지 않습니다.
state.json의 inFlight가 남았다면 제공자 사용량과 기록을 먼저 대조해야 합니다.
프로세스 강제 종료로 .runner.lock이 남은 경우에도 먼저 실행 중인 프로세스가 없는지
확인하세요. 원인을 확인하지 않은 채 실행 폴더를 새로 만들어 반복 호출하지 마세요.
동일 폴더에 실행기를 동시에 두 개 띄우지 않도록 잠금 파일을 사용합니다.

9. 결과 파일

review.html             스테이지별 검수 화면. DEMO·LIVE·준비 상태를 구분합니다.
questions.txt           검증 통과 문항·선택지·정답·해설·핵심 요약·근거 ID
questions.json          검증 통과 문항 JSON 3.0 배열
assignments.json        문항과 스테이지의 연결. 실제 conceptId는 null
stages/1-1.json 등      해당 스테이지의 문항과 완료·부분 상태
summary.json            성공 수·비용·정답 위치 분포·문항별 처리 상태
state.json              재개에 사용하는 실행 기록
bank-snapshot.json      기존 실험 문항과 이번 성공 문항의 중복 검사 목록
attempts/               문항별 요청·결과와 생성기/QV1/QV2 입력·출력
source-provenance.json  KDI·BOK 원문, 자료 해시, 편집 요약의 출처

부분 성공을 전체 성공으로 표시하지 않습니다.
COMPLETE_FOR_REVIEW는 17문항이 AI 검증을 통과했다는 뜻입니다.
사람 검수, DB 저장 승인, 앱 공개, 의미 중복의 완전 제거를 뜻하지 않습니다.

10. 설정 파일의 역할

configs/topics/01-economic-foundations.json
  전체 영역과 사용할 스테이지 파일을 연결합니다.
configs/stages/1-1.json ~ 1-5.json
  문항별 주개념·목표·유형·난이도·상황 지침·정답 위치를 지정합니다.
configs/concepts/economic-foundations.json
  7개 주개념의 학습 목표와 오개념 코드·정의, 근거 ID를 관리합니다.
configs/evidence/economic-foundations-supplement.json
  모형·한계적 사고·유인의 한국어 편집 요약과 원문 출처를 관리합니다.

정답 위치는 전체 17문항에서 1번 5개, 나머지는 각각 4개로 배정합니다.
개별 공개 문항 JSON에 stageCode나 isCorrect를 새로 추가하지 않습니다.
내부 요청에는 선택적 generationConstraints를 추가했습니다.
출제 유형·정답 위치는 코드로 검사하며, 상황 지침의 충족 여부는 QV2가 검토합니다.
QV1에는 정답 위치 지침·해설·오개념을 전달하지 않습니다.

11. 실험용 사전과 보충 근거

개념·오개념 코드는 EXP_로 시작하는 실험용입니다. 운영의 공식 개념 코드가 아닙니다.
KDI·BOK 원문은 기본값으로 ..\data_set\전처리만 한 데이터 폴더에서 ID로 조회합니다.
임베딩이나 벡터 검색은 사용하지 않으며 두 데이터셋 파일을 수정하지 않습니다.

부족한 세 개념은 다음 공식 교육자료의 내용을 바탕으로 별도 요약했습니다.
  경제 모형: OpenStax Principles of Economics 3e, 1.3
  https://openstax.org/books/principles-economics-3e/pages/1-3-how-economists-use-theories-and-models-to-understand-economic-issues
  한계적 사고: OpenStax Principles of Economics 3e, 2.1
  https://openstax.org/books/principles-economics-3e/pages/2-1-how-individuals-make-choices-based-on-their-budget-constraint
  유인: Federal Reserve Bank of St. Louis, Incentives Are All Around Us
  https://www.federalreserveeducation.org/resources/lessons/lesson--incentives-are-all-around-us.pdf

이 요약은 원문 인용·공식 번역이 아니며 사람이 검토하기 전의 편집 자료입니다.
experimentUse=true, productionApproved=false로 구분했습니다.
내부 SourceDocument.approved=true는 이번 로컬 실험의 입력 허용만 뜻하며,
외부 기관의 내용 승인이나 상용 이용·라이선스 검토 완료를 뜻하지 않습니다.
보충 문서 ID도 EXP_SRC_로 구분하므로 실제 서버 허용 목록으로 가장하지 않습니다.
운영 적용 전 공식 개념·목표·오개념·출처 목록에 맞게 교체해야 합니다.

문제은행도 기존 로컬 실험 1건과 같은 실행 폴더의 성공 문항만 포함합니다.
실제 운영 문제은행을 조회한 것이 아닙니다.

12. 코드·테스트

question_generation/stage_runner.py   공통 명령행 실행과 문항별 처리
question_generation/stage_config.py   설정 검사와 ID 기반 원문 조회
question_generation/pilot_runtime.py  호출 기록·비용 중단·잠금·재개 기록
question_generation/stage_review.py   JSON·텍스트·검수 HTML 출력
tests/test_stage_runner.py            재개·비용·실패·누출·중복·HTTP 어댑터 검증

전체 검증:
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m ruff check .

오프라인 DEMO 전체 확인:
.\.venv\Scripts\python.exe -m question_generation.stage_runner --demo --run-dir run-results/topic-1-demo-new

DEMO의 성공은 연결 상태를 확인한 것이며 실제 모델의 정답률·문항 품질 검증이 아닙니다.
다음 주 다른 영역을 추가할 때에는 새 개념 사전·근거 자료·5개 스테이지 설정을 만들고
--config로 새 영역 설정을 전달합니다. 실행기 자체를 영역별로 복제하지 않습니다.

13. 이미 생성된 문제만 다시 검증하기

생성 결과의 Question 객체를 JSON 파일로 저장한 뒤 다음처럼 실행합니다.
기존 generator-output.json처럼 questions 배열에 문제 하나가 담긴 파일도 지원합니다.

.\.venv\Scripts\python.exe -m question_generation.stage_runner --execute --resume --run-dir run-results/topic-1-sonnet --slot 1-2-Q01 --revalidate-candidate run-results/topic-1-sonnet/maintenance/20261125-revalidation/ordinary-original-candidate.json

이 경로는 생성기를 호출하지 않습니다.
원문 조회 → 구조·공식 목록·계산 검사 → 정답을 숨긴 QV1 → QV2 → 중복 검사를 수행합니다.
QV1·QV2의 API 비용은 발생하며 기존 실행 폴더의 누적 비용에 함께 기록됩니다.
검증에 실패해도 자동 재생성하지 않습니다. 수정할 부분을 확인하고 새 후보를 명시적으로 전달합니다.
수정 후보가 통과하면 해당 자리의 현재 문항을 교체하고 이전 시도 파일은 보존합니다.
동일 자리의 이전 문항은 자기 자신과의 중복 검토에서 제외하고 다른 자리 문항은 유지합니다.
이미 통과한 동일 버전을 다시 지정하면 호출하지 않고 건너뜁니다.
재검증은 새 문제 생성이 아니므로 전체 추가 생성 시도 3회 제한에는 포함하지 않습니다.

2026-11-25 수량 감지 보정:
한글 숫자가 단어 내부의 일부인지, 뒤의 글자가 실제 단위·조사인지 확인합니다.
'금액만 해당'의 '만 해', '이해', '공원', '사회', '구분'을 수량으로 오인하지 않도록 보정했습니다.
숫자·수식·'백만 원'·'두 해'·'삼년간' 등은 계속 감지합니다.
이는 형태소 분석기를 사용한 모든 한국어 수량 표현의 완전한 판별기는 아닙니다.

14. Sonnet/Haiku 비교 실험

기존 실제 결과 폴더 topic-1은 topic-1-sonnet으로 이름을 바꿨습니다.
원래 시도·비용 기록은 보존했습니다. 과거 provenance의 topic-1 절대 경로는
새 topic-1-sonnet 아래에서 찾으면 됩니다. path-migration.json을 참고하세요.

소넷 결과: run-results/topic-1-sonnet/review.html
하이쿠 결과: run-results/topic-1-haiku/review.html
비교 화면: run-results/topic-1-model-comparison.html

하이쿠 실험은 생성기만 Haiku이고 두 검증기는 Sonnet입니다.
.env는 수정하지 않았으며 다음 실행 옵션으로 해당 프로세스의 모델만 지정합니다.

.\.venv\Scripts\python.exe -m question_generation.stage_runner --execute --resume --run-dir run-results/topic-1-haiku --generator-model anthropic/claude-haiku-5.5 --blind-model anthropic/claude-sonnet-5.5 --content-model anthropic/claude-sonnet-5.5 --max-cost-usd 1

위 명령은 성공·실패로 처리된 자리를 모두 건너뛰고 미시도 자리만 진행합니다.
첫 비교 실험에서는 실패를 숨기지 않기 위해 내용 오류를 수동으로 고치거나
출력 상한을 변경하지 않았습니다. 수량 검사기 오탐 후보만 원문 그대로 재검증했습니다.
후속 튜닝·재시도는 별도 실험 계획으로 비용과 설정을 기록해야 합니다.

비교 파일 다시 만들기(추가 API 비용 없음):
.\.venv\Scripts\python.exe scripts/compare_stage_runs.py --sonnet run-results/topic-1-sonnet --haiku run-results/topic-1-haiku --output run-results/topic-1-model-comparison

15. 실패 문항만 8,000토큰으로 재생성하기

question_generation/failed_recovery.py는 4,000토큰 하이쿠 실험을 보존하고
별도 폴더에 기존 통과 문항을 가져옵니다. 통과 자리는 다시 호출하지 않습니다.
생성기는 Haiku 8,000토큰, 두 검증기는 Sonnet 4,000토큰으로 고정합니다.
.env는 수정하지 않습니다. 새 단계 비용 한도는 $1이며 이전 비용은 별도 표시합니다.

실패 자리 한 개 시험 (새 빈 폴더에서 최초 1회):
.\.venv\Scripts\python.exe -m question_generation.failed_recovery --execute --parent-run run-results/topic-1-haiku --run-dir run-results/topic-1-haiku-8000 --phase trial

시험 통과 후 남은 실패 자리만 생성:
.\.venv\Scripts\python.exe -m question_generation.failed_recovery --execute --parent-run run-results/topic-1-haiku --run-dir run-results/topic-1-haiku-8000 --phase remaining --resume

후속 단계에서도 실패한 특정 자리만 다시 생성:
.\.venv\Scripts\python.exe -m question_generation.failed_recovery --execute --parent-run run-results/topic-1-haiku --run-dir run-results/topic-1-haiku-8000 --phase remaining --resume --retry-failed --slot 1-5-Q02 --slot 1-5-Q04

후속 생성은 자리별 최대 3회입니다. 성공 자리는 --retry-failed에도 건너뜁니다.
내용 검증 실패는 이전 후보·검증 피드백을, 내부 응답 포장 누락은 코드 검사 피드백을
생성기에 전달합니다. 기존 응답을 자동 보정해 통과시키지 않고 전체 검증을 다시 합니다.
비계산 조건 위반 같은 코드 검사 피드백은 CAP_AND_CODE_FEEDBACK으로 별도 기록합니다.
독립 풀이 입력에는 생성 정답·피드백을 넣지 않습니다.
상한만 바꾼 시도와 피드백도 추가한 시도는 treatment.json에 구분하여 기록합니다.
API 키 자체의 남은 사용 한도는 실행기 예산과 별개입니다.

변경 기록·무결성 검사·재생성 문항만 모은 검수 화면 갱신 (API 호출 없음):
.\.venv\Scripts\python.exe scripts/audit_failed_recovery.py

run-results/topic-1-haiku-8000/review.html                 기존 통과 포함 전체
run-results/topic-1-haiku-8000/recovered-review.html       재생성 통과 문항만
run-results/topic-1-haiku-8000/recovered-questions.json    재생성 통과 문항 JSON
run-results/topic-1-haiku-8000/recovered-assignments.json  JSON 문항 순서와 자리 연결
run-results/topic-1-haiku-8000/unresolved-failures.json    현재 미통과 자리와 이력
run-results/topic-1-haiku-8000/model-change-log-20261125.txt  보고서용 변경 기록

새 단계 비용만으로 전체 17문항 비용을 비교하면 기존 단계 비용이 빠집니다.
모델 비교에는 이전 하이쿠 실험과 후속 단계 비용을 합한 누적을 함께 사용하세요.

16. 소넷 보스 두 문항 추가와 최신 19문항 구성

configs/topics/01-economic-foundations-19.json은 보스7문항 편성입니다.
일반4개×3 + 보스7 = 19문항이며 이전17설정은 변경하지 않았습니다.
stage-plan-2 보스는 정확히7개, stage-plan-1 보스는 기존5개로 해석합니다.

기존 소넷17문항을 보존하고 Q06/Q07만 실제 생성:
.\.venv\Scripts\python.exe -m question_generation.boss_extension --execute

실패 문항만 검증 피드백과 함께 재생성:
.\.venv\Scripts\python.exe -m question_generation.boss_extension --execute --resume --retry-failed

성공 자리는 재호출하지 않습니다. 새 자리별 최대3회, 추가 단계 예산 $0.75,
호출별 사전 여유 $0.15입니다. 모든 역할은 소넷, 출력상한4000을 유지합니다.
추가비용은 원래 소넷17문항 비교비용과 별도 기록합니다. 하이쿠는 호출하지 않습니다.

run-results/topic-1-sonnet-19/review.html                  전체19문항 검수 화면
run-results/topic-1-sonnet-19/additional-boss-questions.json  새 보스2문항만
run-results/topic-1-sonnet-19/additional-boss-questions.txt   새 보스2문항 읽기용

19문항 설정 자체만 준비하거나 새로 전체 실행하려면 공통 실행기에 --config를 명시합니다.
.\.venv\Scripts\python.exe -m question_generation.stage_runner --prepare --config configs/topics/01-economic-foundations-19.json --run-dir run-results/topic-1-19-preparation

HP·크리티컬·게임 플레이는 백엔드와 앱에서 처리합니다.
이 실행기는 문항 편성·생성·검증을 수행하며 운영 DB 저장/공개는 별도입니다.
