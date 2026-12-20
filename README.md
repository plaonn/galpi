# galpi

`GALPI-CONTEXT-PROTOTYPE` — 같은 비서가 사용자와 여러 작업(A·B 등)을 오가도 각 요청에 필요한 맥락만 읽게 하여, 나머지 작업이나 완료한 대화를 모델 입력에 계속 올리지 않기 위한 첫 격리 프로토타입.

> **검증 경계**: 이 저장소의 현재 시험은 로컬 SQLite + stdio MCP 서버와 합성 데이터로 수행한 **로컬 격리 시험**입니다. 실제 Dot(돗토리) 연결이나 실제 Dot 전체 입력 토큰·전달 검증이 아닙니다. 외부 운영 시스템, 운영 데이터, 운영 배포, 외부 노출, 토큰 발급은 건드리지 않습니다.

## 핵심 관계 (최소 3개 엔티티)

```mermaid
erDiagram
    WORK ||--o{ THREAD : "0..N threads"
    WORK ||--o{ DECISION : "0..N checkpoints"
    THREAD ||--o{ MESSAGE : "ordered seq + acked_seq"
    THREAD ||--o{ DECISION : "optional origin thread"
```

- **작업 (`works`)**: 대화 없이 생성 가능. `next_action`, `open_questions`, `status`(`open` / `submitted` / `accepted`)를 가짐. 결과 제출(`submitted`) 뒤에도 사용자 수락(`accepted`) 전까지는 활성(`active=true`, `awaiting_user_acceptance=true`) 상태를 유지.
- **대화 스레드 (`threads` + `messages`)**: 작업 카드 없이 시작 가능(`work_id=null`), 나중에 `thread_link`로 작업에 연결 가능. 한 작업이 복수 스레드와 연결 가능. 새 메시지는 반드시 명시한 `thread_id`로 라우팅되며, `messages_ack` 전까지 재조회·재시작 시 유실되지 않음.
- **결정 체크포인트 (`decisions`)**: 단일 레코드에서 두 뷰를 파생.
  - 대화 보기(`view="thread_detail"`, `evidence_get`): 근거(`rationale`), 대안(`options`), 출처 메시지 ID(`source_message_ids`)를 포함한 상세 카드.
  - 작업 보기(`context_get`의 `work.approved_decisions`): 같은 레코드에서 파생한 한 줄 상태(`one_line`).

## 최소 MCP 인터페이스 (stdio JSON-RPC 2.0, 10개 도구)

| 도구 | 역할 |
| --- | --- |
| `work_upsert` | 작업 생성·수정 (대화 없이 작업만 가능) |
| `work_transition` | `submit`(활성 유지·검수 대기) / `accept`(수락·종료) / `reopen` |
| `works_list` | 작업 목록 조회 (기본 활성만, 대화 본문 미포함) |
| `thread_open` | 새 대화 스레드 생성 (`work_id` 선택 — 카드 없이 시작 가능) |
| `thread_link` | 기존 대화를 작업에 연결 또는 변경/해제 |
| `message_post` | 명시한 `thread_id`로 새 메시지 라우팅 저장 (`client_msg_id` 멱등키 선택) |
| `messages_ack` | `upto_seq`까지 처리 확인 (멱등, 미래 seq 거부) |
| `decision_upsert` | 결정 체크포인트 생성·수정 (상세/한 줄 파생 뷰 동시 반환) |
| `context_get` | 기본 압축 맥락 조회 (작업의 승인된 결정 1줄·다음 행동·대기 질문 + 선택 스레드의 미확인 새 메시지만) |
| `evidence_get` | 명시한 `message_ids` / `decision_ids`만 `max_items` 상한 내에서 제한 조회 |

## 로컬 실행 및 검증

Python 3.11+ 표준 라이브러리만 사용(외부 패키지 설치 불필요).

```bash
# 단위 테스트 + 실제 MCP stdio 서브프로세스 E2E 테스트
PYTHONPATH=src python3 -W error -m unittest discover -s tests -v

# 격리 A/B 로컬 시험 실행 및 결과 리포트 생성
PYTHONPATH=src python3 -m galpi.trial \
  --md-out docs/local-trial-report.md \
  --json-out docs/local-trial-result.json

# MCP stdio 서버 단독 실행 (임시/지정 로컬 DB)
PYTHONPATH=src python3 -m galpi.mcp_server --db /tmp/galpi-local.db
```

로컬 격리 시험 결과는 [docs/local-trial-report.md](docs/local-trial-report.md)와 [docs/local-trial-result.json](docs/local-trial-result.json)에 기록되어 있습니다.
