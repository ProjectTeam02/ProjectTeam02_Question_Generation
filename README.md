# Leren 문제 생성기

Leren 학습 문항을 작성하고 독립적으로 검증하는 Python 프로젝트입니다. 생성된 문항의 정답·해설·보기별 피드백과 출처를 검토한 뒤 백엔드에 전달할 수 있습니다. 튜터 답변 생성은 [ProjectTeam02_AI](https://github.com/ProjectTeam02/ProjectTeam02_AI)에서 관리합니다.

## 현재 제공 범위

| 구성 | 내용 |
| --- | --- |
| `question_generation/`, `schemas/` | LangGraph로 연결한 문항 생성, 정답을 숨긴 독립 풀이(QV1), 근거·해설·선택지 품질 검증(QV2), 내부 요청 및 문항 JSON 3.0 스키마 |
| `configs/`, `scripts/` | 개념·스테이지 출제 설정, 실험용 보조 근거 요약, 배치 준비·비교·복구 도구 |
| `examples/`, `tests/` | 외부 모델을 호출하지 않는 합성 예제와 회귀 테스트 |
| `artifacts/questions-2026-12/` | 9개 영역의 작성 산출물, 일반 108문항·보스 후보 90문항. 파일별 개수와 SHA-256은 [manifest.json](artifacts/questions-2026-12/manifest.json)에 기록 |
| [STAGE_RUNNER_README.txt](STAGE_RUNNER_README.txt) | 배치 준비·실행·재개 참고. 이전 실행 결과를 재개하려면 팀의 해당 실행 디렉터리를 사용 |

작성 산출물은 백엔드 전달용 JSON입니다. [연결한 근거와 등록 상태](artifacts/evidence-2026-12/README.md)를 함께 확인할 수 있습니다. 원래 파일의 `reviewStatus`와 `licenseReviewStatus`를 유지했으며, 운영 DB에서의 현재 승인·공개 상태는 백엔드에서 확인합니다. 예비 문항 전용 자료는 별도 제작·검수합니다.

## 외부 모델 호출 없는 실행

Python 3.12 환경을 사용합니다.

```bash
python -m venv .venv
```

Windows PowerShell에서는 `./.venv/Scripts/Activate.ps1`, macOS·Linux에서는 `source .venv/bin/activate`로 활성화한 뒤 저장소 루트에서 실행합니다.

```bash
python -m pip install -r requirements.lock.txt
python -m pytest -q
python -m question_generation.cli --request examples/request.json --demo --output run-results/demo-result.json
```

데모가 성공하면 `executionMode: DEMO`, `status: SUCCESS`와 문항 한 개를 출력합니다. 생성·검증 응답이 고정된 실행이므로 실제 모델의 정확도나 비용을 평가하는 용도로는 별도의 실험이 필요합니다.

## 실제 실행과 내부 HTTP 계약

- 모델 실행에는 `LLM_BASE_URL`, `LLM_API_KEY`, `QG_MODEL`, `QV1_MODEL`, `QV2_MODEL`을 지정합니다. [.env.example](.env.example)의 값은 빈 설정 예시입니다. CLI와 HTTP는 프로세스 환경을 읽고, 배치 실행기는 `--env-file`도 지원합니다.
- VS Code·터미널에서 `python -m uvicorn main:app --host 127.0.0.1 --port 8000`으로 내부 API를 실행할 수 있습니다. `GET /health`는 프로세스 상태를 반환합니다. `POST /internal/v1/question-generation`은 `X-Internal-API-Key`와 `internal-1` 요청을 사용합니다. 서버 키는 `LEREN_INTERNAL_API_KEY`로 설정합니다.
- 운영에서는 `POST /internal/v1/review-reserve-generation`을 백엔드에 연결합니다. 백엔드가 요청한 승인 문서 ID·버전만 사용합니다. `GET /ready`는 모델 환경변수, 내부 키, 승인 목록과 원문 경로를 확인합니다.
- GitHub Actions의 `review-generator` 워크플로에서 테스트와 컨테이너 빌드를 검증합니다. AWS OIDC 역할을 `AWS_DEPLOY_ROLE_ARN` 저장소 변수에 설정하고 ECR `leren-review-generator`를 준비하면, main 실행에서 커밋 12자리 태그의 ARM64 이미지를 올립니다.
- 스테이지 데이터는 `artifacts/cards-2026-12`, `artifacts/questions-2026-12`, 예비문항 138개는 `artifacts/review-2026-12/reserve-bank.json`에 있습니다. 운영 검수자는 `artifacts/evidence-2026-12/rag-manifest-review.json`에서 승인한 원문·버전을 확인하고 운영 승인 스냅샷을 따로 배포합니다. 컨테이너의 원문은 이 디렉터리와 같은 상대 경로를 사용합니다.
- 스테이지 배치를 준비하려면 팀 승인 자료에 접근한 뒤 `python -m question_generation.stage_runner --prepare --data-dir <자료폴더> --run-dir run-results/prepared`를 실행합니다. 기본 경제 기초 설정은 저장소의 자체 작성 근거를 읽습니다. 별도 파일이 필요한 설정은 참조한 자료 파일만 읽습니다. 준비 모드는 호출 비용이 발생하지 않으며 `--execute`를 선택하면 모델을 호출합니다.
- 생성기는 요청의 근거 자료와 문제은행 목록을 사용해 문항을 검증합니다. 데이터 저장, 공개 승인, 개인별 복습 응시, 중복 생성 방지는 [백엔드](https://github.com/ProjectTeam02/ProjectTeam02_Back)와의 계약으로 관리합니다. 현행 백엔드 문제 생성 DTO와 이 프로젝트의 `internal-1`은 연동 시 변환이 필요합니다.

## 예비 문항과 추가 생성

1. **예비 문항 복습** — 기존 배치 생성기로 개념별 문항을 미리 작성·검수합니다. 백엔드는 틀린 문항과 같은 개념의 미응시 예비 문항을 골라 기존 복습 채점에 연결합니다.
2. **요청 시 추가 생성** — 예비 문항을 소진한 학습자가 직접 요청하면, 백엔드가 개념·오답 피드백·승인 근거·기존 문항 정보를 생성기에 전달합니다. 생성 결과의 승인과 복습 제공은 백엔드에서 처리합니다.

`MAX_REVISIONS`는 한 문항의 초안을 고칠 수 있는 횟수입니다. 기본값은 0입니다. 복습 생성기에서 1로 설정하면 보완이 필요한 초안을 한 번 수정하고 형식, 독립 풀이, 내용, 중복 여부를 다시 검사합니다. 이 과정은 추가 모델 호출을 사용합니다. 수정 한도를 소진하면 `Review generation failed` 로그의 `stage`, `issues`, `revisions`로 마지막 검증 단계와 사유 코드, 수정 횟수를 확인할 수 있습니다. 학습자가 새로 요청할 수 있는지는 백엔드에서 결정합니다.

실제 환경 파일·모델 키·서비스 인증 자료·팀 원문 데이터셋·실행 로그와 모델 원시 응답은 팀의 승인된 경로에서 관리합니다.
