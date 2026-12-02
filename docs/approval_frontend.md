---
title: 결재 신청·대기·승인
audience: frontend
---

# 결재 신청·대기·승인

휴가, 야근, 출장, 지출, 구매 신청을 한곳에서 올리고, 대기 건을 모아 보고, 승인·반려합니다. 인증은 기존 JWT입니다. 경로 앞부분은 `/api/v1/approval`입니다.

신청 행은 각 데이터베이스(`leave`, `attendance`, `trip`, `expense_request`, `purchase_request`)에 그대로 저장됩니다. 표에서 직접 쓰는 기존 방식도 같은 저장 규칙을 탑니다.

## 공통 규칙

- 신청자는 로그인한 사용자의 임직원 행입니다. 사내 이메일이 로그인 이메일과 같은 행을 씁니다. 다른 사람 이름으로는 신청할 수 없습니다(403).
- 새 신청의 `approval_status`는 항상 `대기`입니다. 관리자·소유자에게 알림이 갑니다.
- 승인·반려는 워크스페이스 `owner`·`admin`만 합니다. 승인하면 `approver`에 결정한 사람의 임직원 행이 들어가고, 신청자에게 알림이 갑니다.
- 승인된 신청은 멤버가 고치거나 지울 수 없습니다.

## 출장 승인 추가

출장(`trip`)에도 지출·구매와 같은 승인 절차가 붙었습니다.

- `trip` 데이터베이스에 `승인상태`(`approval_status`: 대기/승인/반려)와 `승인자`(`approver`) 칸이 생깁니다. 시드를 다시 돌리거나 첫 저장 때 자동으로 붙습니다.
- 신청자 칸은 예전처럼 `applicant`입니다.
- 대시보드 `forms`에 출장 대기 건이 더해지고 `breakdown.trip`이 생깁니다([dashboard_frontend.md](dashboard_frontend.md)).

## 신청 API

모두 `201`과 아래 [대기 항목](#대기-항목) 한 건을 돌려줍니다.

### 출장 `POST /trip`

```json
{
  "workspace_id": 1,
  "destination": "부산",
  "purpose": "협력사 방문",
  "start_date": "2026-12-10",
  "end_date": "2026-12-11",
  "estimated_cost": 200000
}
```

- `end_date`를 비우면 시작일과 같습니다. 출장지와 목적 중 하나는 있어야 합니다.
- 같은 날 시작하는 본인 출장이 대기·승인 상태로 있으면 `409`입니다.
- 저장 값: `applicant`=본인, `period`={start,end}, `submitted_at`=지금, `approval_status`=대기.

### 지출 `POST /expense`

```json
{"workspace_id": 1, "title": "", "amount": 12000, "spent_on": "2026-12-01", "category": "교통비", "reason": "고객사 방문"}
```

`title`을 비우면 `2026.12.01 이름 교통비`처럼 만듭니다.

### 구매 `POST /purchase`

```json
{"workspace_id": 1, "title": "모니터", "item_id": 31, "quantity": 2, "amount": 400000, "vendor_id": 12, "needed_on": "2026-12-20", "reason": "신규 입사"}
```

`item_id`는 같은 워크스페이스 `inventory` 행, `vendor_id`는 `clients` 행입니다. 없으면 `400`입니다.

휴가는 기존 `POST /api/v1/leave/request`, 야근은 `POST /api/v1/attendance/overtime`을 씁니다.

## 대기 목록 `GET /pending?workspace_id=1`

```json
{
  "is_manager": true,
  "count": 1,
  "items": [
    {
      "kind": "trip",
      "kind_label": "출장 신청",
      "record_id": 501,
      "database_id": 9,
      "title": "2026.12.10 이멤버 부산",
      "employee": {"id": 77, "title": "이멤버"},
      "requested_at": "2026-12-02T10:11:12+09:00",
      "values": {"destination": "부산", "period": {"start": "2026-12-10", "end": "2026-12-11"}, "purpose": "협력사 방문"}
    }
  ]
}
```

### 대기 항목

| 필드 | 설명 |
|------|------|
| `kind` | `leave`, `overtime`, `trip`, `expense`, `purchase` |
| `record_id` | 결정할 레코드 id. 야근은 근무 기록 행입니다 |
| `employee` | 신청자 임직원 행 |
| `requested_at` | 신청 시각. 야근은 근무 기록의 마지막 수정 시각입니다 |
| `values` | 종류별 요약. 휴가 `leave_type, start_date, end_date, days, reason` / 야근 `work_date, check_in, check_out, overtime_minutes, overtime_reason` / 출장 `destination, period, purpose, estimated_cost` / 지출 `amount, spent_on, reason` / 구매 `item, quantity, amount, vendor, needed_on, reason` |

- 관리자·소유자는 워크스페이스 전체, 멤버는 본인 대기 건만 받습니다(`is_manager`로 구분).
- 최근 신청 순으로 100건까지입니다.

## 승인·반려 `POST /decide`

```json
{"workspace_id": 1, "kind": "trip", "record_id": 501, "decision": "승인"}
```

응답: `{"kind": "trip", "record_id": 501, "title": "...", "status": "승인"}`

| 상태 | 뜻 |
|------|----|
| 403 | 관리자·소유자가 아님 |
| 404 | 그 종류의 데이터베이스나 레코드가 없음 |
| 409 | 대기 중인 건이 아님(이미 처리됨) |

기존 `POST /api/v1/leave/decide`, `POST /api/v1/attendance/overtime/decide`도 그대로 씁니다.

## MCP와의 관계

MCP(ChatGPT, Claude, Hermes)에서는 `trip_request`·`expense_request`·`purchase_request`·`approval_pending`·`approval_decide` 도구가 이 API를 부릅니다. 활동 기록의 출처는 `mcp`로 남습니다. MCP의 일반 레코드 수정으로는 승인상태를 바꿀 수 없고, 관리자 결정은 `approval_decide`로만 합니다.
