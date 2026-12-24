# 갈피

[English](README.md) · 한국어

갈피는 사용자와 AI 비서가 대화를 나누고 일을 이어가기 위한 시험판입니다. 처음부터 작업 카드를 만들 필요는 없습니다. 대화가 실제 작업으로 이어지면 해당 작업에 연결해, 비서가 전체 대화를 다시 읽지 않고도 지금 결정할 일과 다음 행동을 알 수 있게 합니다.

갈피는 대화의 흐름을 잃지 않으면서, 비서에게 맡긴 일과 결정의 책임을 놓치지 않게 하는 것을 지향합니다. [지향점과 개발 원칙](VISION.ko.md)을 참고하세요.

## 동작 방식

- **작업 보기:** 목적, 다음 행동, 열린 질문, 확정한 결정을 봅니다. 비서가 결과를 제출하면 검수 대기로 바뀌고, 사용자가 수락할 때까지 활성 목록에 남습니다.
- **대화 보기:** 한 작업에 연결된 하나 이상의 스레드에서 대화 원문을 봅니다. 같은 결정 기록을 바탕으로 대화에선 상세 카드를, 작업에선 한 줄 체크포인트를 보여줍니다.
- **맥락 조회:** `context_get`은 선택한 스레드에서 아직 처리 확인하지 않은 메시지와 짧은 작업 요약을 가져옵니다. 원문은 필요할 때 `evidence_get`으로 지정한 메시지나 결정만 읽습니다. 한 스레드의 처리 확인이 다른 스레드에 영향을 주지는 않습니다.

로컬 MCP 서버는 SQLite와 stdio를 씁니다. 작업 생성과 검수, 스레드 생성과 연결, 메시지 전송과 처리 확인, 결정 기록과 맥락·근거 조회를 지원합니다.

## 로컬 실행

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

## 현재 상태

합성 데이터로 시험한 로컬 프로토타입입니다. **ChatGPT Dot에는 아직 연결하지 않았습니다.** 시험에서 잰 것은 MCP 응답 분량이며, 실제 Dot 세션에 들어간 전체 토큰 수가 아닙니다. stdio 서버는 로컬 시험용으로, 인증된 다중 사용자 서비스가 아닙니다.

[MIT 라이선스](LICENSE)
