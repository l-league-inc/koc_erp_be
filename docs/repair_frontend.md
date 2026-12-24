---
title: 수리내역서 발급
audience: frontend
---

# 수리내역서 발급

수리가 끝난 장비의 교체·수정 내역을 회사 양식 docx와 PDF로 만듭니다. **발급하면 `교체`로 표시한 부품이 재고 `inventory`의 현재고에서 빠집니다.** 미리보기는 아무것도 저장하지 않습니다. 인증은 기존 JWT입니다.

견적서와 다른 점은 두 가지입니다. 발급 기록이 남고, PDF와 메일은 발급한 문서만 됩니다.

## 유저 플로우

1. 폼 입력이나 자연어 지시로 미리보기를 받습니다. 응답의 `draft`를 폼에 다시 넣습니다. 비어 있던 `item_id`가 채워져 있습니다.
2. `stock`으로 품목별 현재고, 차감 수량, 발급 후 수량을 보여 줍니다.
3. `unmatched`가 있으면 그 부품의 재고 품목을 사용자가 고르게 하고 `item_id`에 넣습니다. 고르기 전에는 발급할 수 없습니다.
4. 발급 버튼은 `POST /statements`를 부릅니다. 문서번호는 서버가 정합니다.
5. `409`에 `shortages`가 있으면 재고가 부족한 것입니다. 아무것도 저장되지 않았습니다. 부족 목록을 보여 주고 사용자가 계속하겠다고 하면 같은 본문에 `allow_shortage: true`를 넣어 다시 보냅니다.
6. 발급한 뒤 PDF 다운로드, 메일 발송, 취소를 할 수 있습니다.

## API

기본 경로는 `/api/v1/repair`입니다.

| 메서드 | 경로 | 역할 | 재고 |
|---|---|---|---|
| POST | `/documents/json` | 미리보기 | 그대로 |
| POST | `/documents/from-instruction/json` | 자연어로 미리보기 | 그대로 |
| POST | `/statements` | 발급 | 차감 |
| GET | `/statements?workspace_id=&page=&page_size=` | 목록. 최근 발급 순, `page_size`는 100까지 | |
| GET | `/statements/{id}` | 상세 | |
| GET | `/statements/{id}/docx`, `/statements/{id}/pdf` | 파일 다운로드 | |
| GET | `/statements/{id}/pdf/json` | `filename`, `content_type`, `pdf_base64` | |
| POST | `/statements/{id}/cancel` | 발급 취소 | 되돌림 |
| POST | `/statements/{id}/send` | PDF를 메일로 발송 | |

### 미리보기

```json
{
  "workspace_id": 1,
  "draft": {
    "client": "LG유플러스",
    "department": "인천운영팀",
    "product_name": "레저파워",
    "product_code": "ESLP440P",
    "received_on": "2026-09-01",
    "completed_on": "2026-09-18",
    "devices": [
      {
        "serial": "LP21010168",
        "parts": [
          {"name": "베터리", "action": "교체"},
          {"name": "하네스", "action": "수정", "work": "단자 확인하고\n재압착함"}
        ]
      }
    ]
  }
}
```

| 부품 필드 | 설명 |
|---|---|
| `name` | 구분 칸에 그대로 적힙니다 |
| `action` | `교체` 또는 `수정`. 기본은 `교체`. `수정`은 재고에서 빠지지 않습니다 |
| `work` | 점검 및 조치 내용. `교체`에서 비우면 `파손품 제거하고 / 신규품 교체함`. `수정`은 필수. 줄바꿈 하나로 두 줄까지 나뉩니다 |
| `qty` | 기본 1. 2 이상이고 비고가 비어 있으면 비고에 `2개`처럼 적힙니다 |
| `note` | 비고 |
| `item_id` | 차감할 `inventory` 레코드 id. 비우면 부품명으로 찾습니다 |

`product_name`과 `product_code`를 빼면 `레저파워`, `ESLP440P`입니다. 장비와 부품 수 제한은 없습니다.

응답은 `filename`, `content_type`, `draft`, `stock`, `unmatched`, `docx_base64`입니다. 문서번호 칸은 `발급 시 부여`입니다.

```json
{
  "stock": [
    {"item_id": 12, "item_title": "배터리팩(BMS포함)", "required": 1, "current": 31, "deducted": 1, "shortage": 0, "remaining": 30}
  ],
  "unmatched": [{"serial": "LP21010172", "name": "하네스"}]
}
```

`current`가 `null`이면 현재고 칸이 비어 있는 품목입니다. 발급해도 빈칸 그대로이고 전량이 `shortage`로 남습니다.

자연어는 `{"workspace_id", "instruction", "model"}`입니다. 말하지 않은 값은 만들지 않으며 무엇이 빠졌는지 400으로 알립니다.

### 부품명과 재고 품목

공백과 `베터리`/`배터리` 차이는 무시합니다. 다음 이름은 정해진 품목에서 빠집니다.

| 서류의 부품명 | 재고 품목 |
|---|---|
| 배터리, 베터리 | 배터리팩(BMS포함) |
| AC콘센트 | 220V 콘센트 |

그 밖에는 품목명이 같아야 합니다(`전면판넬` = `전면 판넬`). 없거나 같은 이름이 여러 개면 `unmatched`입니다. `item_id`를 보내면 이름보다 먼저 씁니다. **부품명을 고치면 그 부품의 `item_id`를 비우고 미리보기를 다시 부르세요.** 비우지 않으면 이전 품목에서 빠집니다.

### 발급

```json
{
  "workspace_id": 1,
  "request_id": "b4f0c2f2-6d0e-4a52-9f0e-0a2f0c1d7e11",
  "draft": {},
  "after_service_id": 345,
  "allow_shortage": false
}
```

- `request_id`: 발급 한 건마다 새로 만드는 UUID(8~64자)입니다. 같은 값으로 다시 보내면 재고를 또 빼지 않고 이미 발급한 건을 돌려줍니다. 응답을 받지 못해 재시도할 때와 `allow_shortage`로 다시 보낼 때는 같은 값을 씁니다. 다음 서류를 작성할 때 새로 만듭니다. 같은 값으로 내용이 다르면 `409`입니다.
- `after_service_id`: 선택. 고른 A/S 접수 건의 원본 문서번호, 장비 일련번호, 수리대수, 완료일, 조치결과를 채웁니다. 처리상태는 바꾸지 않습니다.
- 문서번호는 `{product_code} AS-{완료 연-월}-{순번}`입니다. A/S 대장에 손으로 적은 번호 다음부터 이어지고, 취소한 번호는 다시 쓰지 않습니다.

응답(목록·상세·취소도 같은 모양)은 `id`, `workspace_id`, `document_no`, `status`(`issued`/`cancelled`), `draft`, `movements`, `after_service_id`, `issued_by_name`, `cancelled_by_name`, `cancelled_at`, `created_at`입니다. `movements` 항목은 `item_id`, `item_title`, `required`, `deducted`, `shortage`입니다.

재고 부족 `409`:

```json
{
  "detail": "재고가 부족합니다. PCB 필요 7, 현재고 5",
  "shortages": [{"item_id": 4, "item_title": "PCB", "required": 7, "current": 5, "deducted": 5, "shortage": 2, "remaining": 0}]
}
```

### 취소

발급한 사람이나 관리자·소유자만 할 수 있습니다. 실제로 뺀 수량(`deducted`)만 지금의 현재고에 더합니다. A/S 대장은 발급할 때 적은 값이 그대로인 칸만 되돌립니다. 취소한 문서는 다운로드와 메일이 `409`입니다. 내용을 고치려면 취소하고 새 `request_id`로 다시 발급합니다.

### 메일

본문은 `to`, `subject`, `body`, `cc`, `bcc`입니다. 회사 대표 메일로 보내려면 `send_as: "representative"`를 더합니다. 워크스페이스는 수리내역서의 것을 씁니다. 제목과 본문이 비어 있으면 서버가 채웁니다. 메일 계정 오류는 [mail_frontend.md](mail_frontend.md)와 같습니다.

## 에러

`detail`을 그대로 보여 주세요.

- 400: 필수값 누락, 완료일이 접수일보다 빠름, 일련번호 중복, `수정`인데 조치 내용 없음, 재고 품목 미정, A/S 건 없음, PDF 변환 실패
- 403: 워크스페이스 멤버가 아님, 취소 권한 없음, 관리자 전용으로 잠근 재고를 멤버가 발급
- 404: 수리내역서 없음
- 409: 재고 부족(`shortages` 있음), 같은 `request_id`에 다른 내용, 이미 취소함, 취소할 때 품목이 삭제됐거나 현재고가 빈칸

## 업무 대화

고정 스킬 이름은 `repair`, 도구는 `propose_create_repair`, 초안 `kind`는 `create_repair`입니다. `payload`는 `draft` 필드에 `after_service_id`와 `stock`을 더한 값입니다. **확정하면 바로 발급되고 재고가 빠집니다.** 확정 전에 `payload.stock`의 차감·부족 수량을 카드에 보여 주세요. 확정은 거기에 표시된 부족까지 동의한 것으로 처리합니다. 그사이 재고가 더 줄었으면 `409`이고 초안을 다시 만들어야 합니다.

확정 응답 `repairs` 항목은 `action_id`, `statement_id`, `document_no`, `stock`입니다. PDF와 메일은 `statement_id`로 위 API를 부릅니다.

## MCP

`repair_draft`, `repair_from_instruction`, `repair_issue`, `repair_list`, `repair_pdf`, `repair_send`를 공개합니다. 취소는 열지 않습니다.

## 구현 체크리스트

- 발급 버튼에 재고에서 빠진다는 안내와 `stock` 표를 함께 둔다.
- 발급 요청 중에는 버튼을 막고, 재시도에는 같은 `request_id`를 쓴다.
- `409`는 `shortages`가 있을 때만 부족 확인 창을 띄운다.
- 발급·취소 뒤 재고와 A/S 표를 다시 불러온다.
- 사용자가 재고 수량을 따로 고치게 안내하지 않는다. 두 번 빠진다.

## 비범위

- 발급한 문서 수정. 취소하고 다시 발급한다.
- 이 기능 전에 발급한 수리내역서의 재고 소급 차감.
- 회사 문서함 자동 업로드.
