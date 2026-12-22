---
title: 워크봇 대화방 API
audience: frontend
---

# 워크봇 대화방 API

새 워크봇 화면(대화형)에 쓰는 API입니다. 기존 워크봇 화면 API([workbot_frontend.md](workbot_frontend.md))는 경로와 동작이 그대로이고 응답 필드만 늘었습니다. 인증은 기존 JWT, 기본 경로는 `/api/v1/workbot`입니다.

## 추가된 것

| 요청 | 추가 내용 |
|------|-----------|
| 대화 기록 저장·조회 | `POST /chat`, `GET /chat`. 메시지마다 `workbot_id`, `run_id`가 붙습니다 |
| 문장으로 워크봇 고르기 | `POST /chat` 답 메시지의 `decision`, `workbot_id` 또는 `draft`, `content`(답 문장) |
| 실행 진행 단계 | 실행 항목의 `step_total`, `step_index`, `step_name`, 새 상태 `running`, `GET /run/{run_id}` |
| 실행 결과 구조화 | 실행 항목의 `result`(`summary`, `columns`, `items`, `needs_review`, `follow_ups`), `POST /run/{run_id}/follow-up/{index}` |

## 유저 플로우

1. 화면에 들어오면 `GET /chat?workspace_id=1&limit=30`으로 최근 메시지를 받습니다. 최신이 먼저 오므로 뒤집어 아래쪽을 최신으로 그립니다. 위로 스크롤하면 `next_before_id`를 `before_id`로 넘겨 이전 메시지를 이어 받습니다. `null`이면 끝입니다.
2. 보내기는 `POST /chat`입니다. 응답의 `user_message`와 `reply`를 순서대로 붙입니다.
3. `reply.decision`에 따라 그립니다.
   - `run`: `reply.run`이 `status: "running"`으로 옵니다. `GET /run/{run_id}`를 1~2초마다 불러 진행 단계를 그리고, `status`가 `running`이 아니면 멈춘 뒤 결과 카드를 그립니다.
   - `select`: `reply.workbot_id`의 봇 카드와 답 문장을 보여 줍니다. 실행하지 않았습니다.
   - `draft`: `reply.draft`를 미리보기로 보여 줍니다. 저장 버튼은 기존 `POST /api/v1/workbot`에 `draft` 필드와 `workspace_id`를 보냅니다. 서버에는 아직 봇이 없습니다.
   - `reply`: 답 문장만 보여 줍니다.
4. 결과 카드에는 `result.summary`, 표(`columns`·`items`), `needs_review`이면 확인 필요 표시, `follow_ups` 버튼을 그립니다. 버튼을 누르면 `POST /run/{run_id}/follow-up/{index}`를 부릅니다.
5. `waiting` 실행의 확정은 기존 `POST /run/{run_id}/confirm`입니다.

## 대화 보내기 `POST /chat`

```json
{"workspace_id": 1, "content": "재고 부족한 품목 확인해줘", "model": ""}
```

- `content`는 2000자 이하입니다. 공백뿐이면 400입니다.
- `model`을 비우면 `GET /api/v1/agent/model`의 선택을 씁니다. 값을 넣으면 그 선택도 바뀝니다(초안 API와 같음).
- 워크스페이스 멤버가 아니면 403입니다.
- 모델 호출이 실패하면 502이고 두 메시지 모두 저장되지 않습니다. 입력을 되살려 다시 보내게 하면 됩니다.

응답 201:

```json
{
  "user_message": {
    "id": 11, "workspace_id": 1, "role": "user", "content": "재고 부족한 품목 확인해줘",
    "decision": "", "workbot_id": null, "run_id": null, "draft": null, "run": null,
    "created_at": "2026-12-22T10:00:00"
  },
  "reply": {
    "id": 12, "workspace_id": 1, "role": "assistant",
    "content": "'재고 점검봇' 워크봇을 지금 실행합니다.",
    "decision": "run", "workbot_id": 3, "run_id": 41, "draft": null,
    "run": {"id": 41, "status": "running", "step_total": 4, "step_index": 0, "step_name": "실행 준비", "...": "..."},
    "created_at": "2026-12-22T10:00:01"
  }
}
```

| `decision` | 뜻 | 채워지는 필드 |
|------------|----|---------------|
| `run` | 기존 봇을 지금 실행함 | `workbot_id`, `run_id`, `run` |
| `select` | 맞는 기존 봇을 안내만 함 | `workbot_id` |
| `draft` | 맞는 봇이 없어 새 봇 초안을 냄 | `draft` |
| `reply` | 답만 함 | 없음 |

- 후보는 그 워크스페이스의 최근 워크봇 50개입니다(꺼진 봇 포함). 이 대화방의 최근 메시지 10개를 문맥으로 함께 봅니다.
- 실행 권한(만든 사람이나 워크스페이스 `owner`·`admin`)이 없는데 실행을 요청하면 서버가 `select`로 바꾸고 이유를 `content`에 넣습니다.
- 초안을 만들지 못하면 `reply`로 바꾸고 이유를 `content`에 넣습니다.
- `draft` 모양은 `POST /draft` 응답과 같습니다(`name`, `description`, `instruction`, `database_slug`, `schedule`, `estimated_minutes`, `spec`).

## 대화 기록 `GET /chat`

| 쿼리 | 설명 |
|------|------|
| `workspace_id` | 선택. 없으면 속한 모든 워크스페이스의 내 메시지 |
| `before_id` | 선택. 이 id보다 앞선 메시지 |
| `limit` | 1~100, 기본 30 |

```json
{"messages": [{"id": 12, "role": "assistant", "...": "..."}, {"id": 11, "role": "user", "...": "..."}], "next_before_id": 11}
```

- 내 메시지만 옵니다. 같은 워크스페이스라도 다른 사람의 대화는 보이지 않습니다.
- 메시지의 `run`은 조회 시점의 상태입니다. 실행 중이면 `running`과 지금 단계가 옵니다.

## 실행 항목

기존 필드(`id`, `workbot_id`, `status`, `summary`, `record_ids`, `payload`, `created_at`)는 그대로이고 아래가 늘었습니다. `GET /run`, `GET /run/{run_id}`, `POST /{workbot_id}/run`, `POST /run/{run_id}/confirm`, 대화 메시지의 `run` 모두 같은 모양입니다.

- `status`에 `running`(실행 중)이 생겼습니다. 나머지는 `success`, `waiting`, `failed`입니다.
- `step_total`: 전체 단계 수
- `step_index`: 지금 단계 순번(1부터). 0은 시작 전이고, 끝나면 `step_total`과 같습니다.
- `step_name`: 지금 단계 이름. 끝나면 `완료`, 확인 대기면 `확인 대기`입니다. 실패하면 실패한 단계 이름이 남습니다.
- `result`: 아래 [결과](#결과)

| `spec.action` | 단계 |
|---------------|------|
| `notify` | 1 조건에 맞는 레코드 조회 → 2 알림 보내기 |
| `create_record` | 1 만들 내용 확인 → 2 레코드 만들기 |
| `agent` | 1 지시 확인 → 2 자료 조회·작성 → 3 결과 정리 → 4 알림 보내기 |

- 확인 후 실행(`requires_confirmation`) 봇은 마지막 단계 이름이 `확인 요청`입니다.
- `agent`의 2단계는 순번이 2로 그대로이고, 도구를 부를 때마다 `step_name`이 `레코드 조회`, `웹 검색`, `문서 검색`, `문서 읽기`, `멤버 확인`, `영역 확인`, `영역 속성 확인`, `레코드 만들기`, `레코드 고치기`로 바뀝니다.
- 표시 예: `2/4 웹 검색`. 조건에 맞는 레코드가 없는 `notify`는 1단계에서 바로 `완료`가 됩니다.
- 1시간 넘게 `running`인 실행은 서버가 `failed`(`실행이 중단되었습니다.`)로 닫습니다.

## 결과

```json
{
  "summary": "안전재고보다 적은 품목이 1건 있습니다.",
  "columns": [
    {"key": "item", "label": "품목"},
    {"key": "stock", "label": "현재고"},
    {"key": "threshold", "label": "기준 수량"}
  ],
  "items": [{"item": "필터A", "stock": 2, "threshold": 10, "record_id": 88}],
  "needs_review": true,
  "follow_ups": [
    {
      "label": "발주 요청 만들기",
      "kind": "create_record",
      "database_id": 4,
      "database_slug": "purchase",
      "title": "필터A 발주 요청",
      "values": {"quantity": 8, "status": "대기"},
      "done": false,
      "record_id": null
    }
  ]
}
```

- `columns` 순서대로 표를 그립니다. `items` 칸의 값은 문자, 숫자, 참·거짓, `null` 중 하나입니다. `record_id`가 있는 행은 레코드로 링크합니다.
- `needs_review`는 사람이 결과를 보고 판단해야 하면 true입니다. `waiting` 실행은 언제나 true이고, 확정한 뒤에는 `agent`가 직접 표시한 경우만 남습니다.
- `follow_ups`는 최대 5개이고 지금은 `kind`가 `create_record`뿐입니다. `values`의 키는 그 영역 속성 slug입니다.
- 동작별로 채워지는 내용:
  - `notify`: 열은 제목과 조건에 쓴 속성, 행은 걸린 레코드(최대 20개, 전체 건수는 `summary`)
  - `create_record`: 만든 레코드 한 줄. 확인 대기면 `record_id`가 없고 확정하면 생깁니다.
  - `agent`: 모델이 정리한 표와 후속 동작. 표가 없으면 빈 배열이고 `summary`만 있습니다.
  - `running`, `failed`: `summary`가 비고 표도 비어 있습니다. 실패 사유는 기존 `summary` 필드에 있습니다.
- 이 기능 이전의 실행은 `result.summary`에 기존 `summary`가 들어가고 표는 비어 있습니다.

## 실행 상세 `GET /run/{run_id}`

실행 항목 하나입니다. 같은 워크스페이스 멤버면 볼 수 있습니다. 다른 워크스페이스 실행은 403, 없으면 404입니다.

## 후속 동작 `POST /run/{run_id}/follow-up/{index}`

- `index`는 `result.follow_ups`의 순번(0부터)입니다.
- 본문은 `{}`이면 제안 값 그대로 만듭니다. 사용자가 고쳤으면 `{"title": "...", "values": {...}}`를 보냅니다. `values`를 보내면 제안 값을 통째로 대신합니다.
- 만든 사람이나 관리자만 할 수 있습니다. 레코드는 요청한 사람 이름으로 만들어집니다.
- 응답은 갱신된 실행 항목입니다. `follow_ups[index].done`이 true가 되고 `record_id`가 채워집니다.
- 오류: 이미 실행함 400, 없는 `index` 404, `running`·`failed` 실행 400, 권한 없음 403, 값 오류 400(속성 이름이 메시지에 나옵니다).

## 기존 화면 영향

- `GET /run` 목록에 실행 중인 항목(`running`)이 보일 수 있습니다. 기존 `runStatus`는 모르는 상태를 원문 그대로 보여 주므로 `running` 라벨을 `실행 중`으로 하나 더하면 됩니다.
- 기존 `POST /{workbot_id}/run`은 전처럼 끝날 때까지 기다린 뒤 응답합니다. 필드만 늘었습니다.
- `GET /stats`는 `running`을 세지 않습니다.
- `agent` 봇 알림 문구는 `message: 결과 요약`입니다. 전에는 모델 답 전체가 들어갔고, 이제는 `result.summary`가 들어갑니다.

## 구현 체크리스트

- 대화 목록은 `next_before_id`로 위쪽을 이어 받습니다. 새로 보낸 메시지는 응답의 두 메시지를 아래에 붙입니다.
- `decision`이 `run`이면 `GET /run/{run_id}`를 폴링하고, `running`이 아니면 멈춥니다. 화면을 떠났다 오면 기록의 `run` 상태로 다시 그립니다.
- 진행 표시는 `step_index/step_total step_name`입니다. `step_index`가 0이면 `실행 준비`입니다.
- 결과 카드는 `result`만으로 그립니다. 기존 `summary`는 실패 사유 표시에 씁니다.
- `follow_ups[i].done`이면 버튼을 끄고 `record_id`로 링크합니다.
- `draft` 저장은 기존 생성 API를 그대로 씁니다.
