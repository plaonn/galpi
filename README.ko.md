# 갈피

[English](README.md) · 한국어

갈피는 사용자와 비서의 대화 원문을 보존하면서 맡긴 일과 결정, 검수 책임을 함께 보여 줍니다. [지향점과 개발 원칙](VISION.ko.md)을 참고하세요.

[갈피 런타임](runtime/README.md)은 웹 작업공간과 HTTP 기반 MCP 도구 38개를 제공합니다. 제품 개발과 설정, [합성 검증](runtime/README.md#verification)은 이 경로에서 시작하세요.

## 초기 stdio 프로토타입

아래 예시와 측정 결과는 `src/galpi`의 초기 프로토타입을 다룹니다. 프로토타입은 자체 데이터베이스와 통신 방식을 사용합니다.

### 동작 방식

- **작업 보기:** 목적, 다음 행동, 열린 질문, 확정한 결정을 봅니다. 비서가 결과를 제출하면 검수 대기로 바뀌고, 사용자가 수락할 때까지 활성 목록에 남습니다.
- **대화 보기:** 한 작업에 연결된 하나 이상의 스레드에서 대화 원문을 봅니다. 같은 결정 기록을 바탕으로 대화에선 상세 카드를, 작업에선 한 줄 체크포인트를 보여줍니다.
- **맥락 조회:** `context_get`은 선택한 스레드에서 아직 처리 확인하지 않은 메시지와 짧은 작업 요약을 가져옵니다. 원문은 필요할 때 `evidence_get`으로 지정한 메시지나 결정만 읽습니다. 한 스레드의 처리 확인이 다른 스레드에 영향을 주지는 않습니다.

로컬 MCP 서버는 SQLite와 stdio를 씁니다. 작업 생성과 검수, 스레드 생성과 연결, 메시지 전송과 처리 확인, 결정 기록과 맥락·근거 조회를 지원합니다.

### 로컬 실행

Python 3.11 이상이 필요하며 외부 패키지는 필요하지 않습니다.

```sh
PYTHONPATH=src python3 -W error -m unittest discover -s tests -v
PYTHONPATH=src python3 -m galpi.mcp_server --db /tmp/galpi-local.db
```

합성 데이터로 A/B 시험을 재현하려면:

```sh
PYTHONPATH=src python3 -m galpi.trial \
  --md-out docs/local-trial-report.md \
  --json-out docs/local-trial-result.json
```

[로컬 시험 보고서](docs/local-trial-report.md)와 [원본 결과](docs/local-trial-result.json)를 참고하세요.

### 현재 상태

초기 프로토타입의 로컬 시험은 합성 데이터로 MCP 응답 분량을 측정했습니다. 연결된 비서의 전체 입력 토큰 수는 측정하지 않았습니다. stdio 서버는 로컬 시험용입니다.

[MIT 라이선스](LICENSE)
