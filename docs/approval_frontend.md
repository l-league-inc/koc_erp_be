---
title: 결재 신청·대기·승인
audience: frontend
---

# 결재 신청·대기·승인

휴가, 야근, 출장, 지출, 구매 신청을 한곳에서 올리고, 대기 건을 모아 보고, 승인·반려합니다. 승인된 출장은 신청자가 취소 요청을 보낼 수 있습니다([출장 취소](#출장-취소)). 인증은 기존 JWT입니다. 경로 앞부분은 `/api/v1/approval`입니다.

신청 행은 각 데이터베이스(`leave`, `attendance`, `trip`, `expense_request`, `purchase_request`)에 그대로 저장됩니다. 표에서 직접 쓰는 기존 방식도 같은 저장 규칙을 탑니다.

## 공통 규칙

- 신청자는 로그인한 사용자의 임직원 행입니다. 사내 이메일이 로그인 이메일과 같은 행을 씁니다. 다른 사람 이름으로는 신청할 수 없습니다(403).
- 새 신청의 `approval_status`는 항상 `대기`입니다. 관리자·소유자에게 알림이 갑니다.
- 승인·반려는 워크스페이스 `owner`·`admin`만 합니다. 승인하면 `approver`에 결정한 사람의 임직원 행이 들어가고, 신청자에게 알림이 갑니다.
- 반려할 때 사유를 남길 수 있습니다(선택). 사유는 각 행의 `반려사유` 칸(`reject_reason`, 야근은 `overtime_reject_reason`)에 저장되고, 신청자는 본인 행에서 봅니다. 아래 [반려 사유](#반려-사유)를 보세요.
- 승인된 신청은 멤버가 고치거나 지울 수 없습니다.

## 출장 승인 추가

출장(`trip`)에도 지출·구매와 같은 승인 절차가 붙었습니다.

- `trip` 데이터베이스에 `승인상태`(`approval_status`: 대기/승인/반려)와 `승인자`(`approver`) 칸이 생깁니다. 시드를 다시 돌리거나 첫 저장 때 자동으로 붙습니다.
- 신청자 칸은 예전처럼 `applicant`입니다.
- 대시보드 `forms`에 출장 대기 건이 더해지고 `breakdown.trip`이 생깁니다([dashboard_frontend.md](dashboard_frontend.md)).
- `복귀시각`(`returned_at`) 칸이 생깁니다. 값은 근태 화면의 출장 복귀 버튼(`POST /api/v1/attendance/trip-return`)만 넣습니다. 승인된 출장에도 들어가고 승인상태는 바꾸지 않습니다. 멤버는 표에서 고칠 수 없고 관리자는 고칠 수 있습니다. 자세한 내용은 [attendance_frontend.md](attendance_frontend.md#출장-복귀)를 보세요.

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
| `kind` | `leave`, `overtime`, `trip`, `trip_cancel`(승인된 출장의 취소 요청), `expense`, `purchase` |
| `record_id` | 결정할 레코드 id. 야근은 근무 기록 행입니다 |
| `employee` | 신청자 임직원 행 |
| `requested_at` | 신청 시각. 야근과 출장 취소는 그 행의 마지막 수정 시각입니다 |
| `values` | 종류별 요약. 휴가 `leave_type, start_date, end_date, days, reason` / 야근 `work_date, check_in, check_out, overtime_minutes, overtime_reason` / 출장 `destination, period, purpose, estimated_cost` / 출장 취소 `destination, period, purpose, cancel_reason` / 지출 `amount, spent_on, reason` / 구매 `item, quantity, amount, vendor, needed_on, reason` |

- 관리자·소유자는 워크스페이스 전체, 멤버는 본인 대기 건만 받습니다(`is_manager`로 구분).
- 최근 신청 순으로 100건까지입니다.

## 승인·반려 `POST /decide`

```json
{"workspace_id": 1, "kind": "trip", "record_id": 501, "decision": "반려", "reason": "일정 재조정 필요"}
```

응답: `{"kind": "trip", "record_id": 501, "title": "...", "status": "반려", "reject_reason": "일정 재조정 필요"}`

- `reason`은 선택입니다. 500자 이하이고 앞뒤 공백은 지웁니다. 501자 이상이면 400입니다.
- 승인할 때 보낸 `reason`은 무시합니다.

| 상태 | 뜻 |
|------|----|
| 403 | 관리자·소유자가 아님 |
| 404 | 그 종류의 데이터베이스나 레코드가 없음 |
| 409 | 대기 중인 건이 아님(이미 처리됨) |

기존 `POST /api/v1/leave/decide`, `POST /api/v1/attendance/overtime/decide`도 그대로 씁니다. 두 API도 같은 `reason`을 받습니다.

## 반려 사유

반려 버튼을 누르면 사유 입력 모달을 띄우고, 입력값을 `reason`으로 보내 주세요. 비워도 반려됩니다.

| 종류 | 저장 칸 | 응답에서 보는 곳 |
|------|---------|------------------|
| 휴가 | `leave.reject_reason` | `/leave/decide` 응답 `leave.reject_reason` |
| 야근 | `attendance.overtime_reject_reason` | `/attendance/overtime/decide` 응답 `overtime_reject_reason`(없으면 `null`) |
| 출장·지출·구매 | `trip`·`expense_request`·`purchase_request`의 `reject_reason` | — |
| 공통 | — | `/approval/decide` 응답 `reject_reason`(없으면 `""`) |

- 반려하면서 사유를 주면 칸에 저장합니다. 승인하면 남아 있던 사유를 비웁니다.
- 신청자가 반려된 건을 고쳐 다시 `대기`로 올려도 사유는 다음 결정까지 남습니다. 내 신청 목록에서 `반려` 행이면 사유를 함께 보여 주세요.
- 사유는 관리자만 씁니다. 멤버 경로(멤버, MCP·에이전트)에서 바꾸면 403 `반려 사유는 관리자만 적을 수 있습니다.`입니다. 표에서 바뀌지 않은 값을 같이 보내는 것은 괜찮습니다.
- 복제하면 사유는 따라오지 않습니다.
- 휴가·출장·지출·구매의 반려 알림 문구 끝에 ` 사유: …`가 붙고, `metadata.reason`에도 들어갑니다. 사유가 없으면 둘 다 없습니다. 야근 결정에는 지금도 신청자 알림이 없습니다.
- 칸은 시드를 다시 돌리거나 해당 데이터베이스의 첫 저장·결정 때 자동으로 붙습니다.

## 출장 취소

출장 상세 화면에 취소 버튼을 둡니다. 누가 어떤 출장을 누르느냐에 따라 바로 취소되거나, 관리자에게 취소 요청이 갑니다.

| 출장 상태 | 신청자(멤버) | 관리자·소유자 |
|-----------|--------------|---------------|
| 대기 | 바로 취소 | 바로 취소 |
| 승인 | **취소 요청** → 관리자가 승인하면 취소 | 바로 취소 |
| 반려 · 취소 · 복귀 처리됨 | 취소 불가(409) | 취소 불가(409) |

- 취소되면 `approval_status`가 `취소`가 됩니다. 출장 승인상태 선택지에 `취소`가 더해졌습니다.
- 취소된 출장은 근태의 오늘 출장(`attendance/today`의 `trip`)에서 빠지고, 같은 날 출장을 다시 신청할 수 있습니다.
- 멤버는 취소된 출장을 고칠 수 없습니다(403 `취소된 출장 신청은 수정할 수 없습니다.`). 관리자는 표에서 고칠 수 있습니다.

### 새로 생기는 칸 (`trip`)

첫 저장·결정·취소 때 자동으로 붙습니다.

| 칸 | slug | 값 |
|----|------|----|
| 취소요청 | `cancel_status` | 비어 있음(요청 없음), `대기`, `승인`, `반려` |
| 취소사유 | `cancel_reason` | 신청자가 적은 사유 |
| 취소반려사유 | `cancel_reject_reason` | 관리자가 취소 요청을 반려한 사유 |

세 칸은 취소 API로만 바뀝니다. 멤버가 표나 MCP 일반 수정으로 바꾸면 403입니다.

### 취소 상태 `GET /trip/{record_id}/cancel?workspace_id=1`

상세 화면을 열 때 불러 버튼과 결과 표시를 정합니다. 신청자와 관리자·소유자만 볼 수 있습니다(그 밖에는 403).

```json
{
  "record_id": 501,
  "title": "2026.12.28 이멤버 광주",
  "result": "",
  "approval_status": "승인",
  "cancel_status": "반려",
  "cancel_reason": "고객사 일정 연기",
  "cancel_reject_reason": "이미 예약 완료",
  "cancel_mode": "request",
  "blocked_reason": ""
}
```

| `cancel_mode` | 버튼 |
|---------------|------|
| `cancel` | `출장 취소`: 누르면 바로 취소됩니다 |
| `request` | `취소 요청`: 관리자 승인 뒤 취소된다고 안내합니다 |
| `""` | 버튼을 숨기거나 막고 `blocked_reason`을 보여 줍니다 |

`blocked_reason` 문구는 `이미 취소된 출장입니다.`, `반려된 출장은 취소할 수 없습니다.`, `복귀 처리된 출장은 취소할 수 없습니다.`, `이미 취소 요청을 보냈습니다. 관리자 처리를 기다려 주세요.` 중 하나입니다.

취소 요청 결과는 `cancel_status`로 보여 주세요.

| `cancel_status` | 표시 예 |
|-----------------|---------|
| `대기` | 취소 요청 중 · 관리자 확인을 기다립니다 |
| `승인` | 취소됨 (`approval_status`도 `취소`) |
| `반려` | 취소 요청 반려 · `cancel_reject_reason` · 출장은 승인 그대로. 다시 요청할 수 있습니다 |

### 취소·취소 요청 `POST /trip/{record_id}/cancel`

```json
{"workspace_id": 1, "reason": "고객사 일정 연기"}
```

응답은 위 상태와 같은 모양이고 `result`가 채워집니다.

- `result: "cancelled"`: 바로 취소됐습니다. 관리자가 남의 출장을 취소했으면 신청자에게 알림이 갑니다(`출장 신청이 취소되었습니다. (건명) 사유: …`).
- `result: "requested"`: 취소 요청을 보냈습니다. `cancel_status`가 `대기`가 되고 관리자·소유자에게 `OOO님이 출장 취소 요청을 올렸습니다.` 알림이 갑니다.
- `reason`은 선택이고 500자 이하입니다. 다시 요청하면 지난 `cancel_reject_reason`은 지웁니다.
- 관리자가 대기 중인 취소 요청이 있는 출장을 바로 취소하면 요청도 `승인`으로 닫히고, 신청자가 적은 `cancel_reason`은 그대로 둡니다.

| 상태 | 뜻 |
|------|----|
| 403 | 본인 출장도 아니고 관리자·소유자도 아님 |
| 404 | 출장 데이터베이스나 레코드가 없음 |
| 409 | 이미 취소·반려·복귀 처리됨, 또는 취소 요청이 대기 중 |

### 관리자 처리

취소 요청은 [대기 목록](#대기-목록-get-pendingworkspace_id1)에 `kind: "trip_cancel"`, `kind_label: "출장 취소"`로 나옵니다. 같은 `POST /decide`로 처리합니다.

```json
{"workspace_id": 1, "kind": "trip_cancel", "record_id": 501, "decision": "반려", "reason": "이미 예약 완료"}
```

- 승인: `cancel_status`=`승인`, `approval_status`=`취소`. 신청자에게 `출장 취소 요청이 승인되었습니다. (건명)` 알림이 갑니다.
- 반려: `cancel_status`=`반려`, `approval_status`는 `승인` 그대로, `reason`은 `cancel_reject_reason`에 저장됩니다. 알림 끝에 ` 사유: …`가 붙습니다.
- 응답의 `status`는 취소 요청의 상태, `reject_reason`은 `cancel_reject_reason`입니다.
- 알림 `metadata`는 `{"kind": "approval_decision", "workspace_id", "record_id", "database_slug": "trip", "decision", "approval_kind": "trip_cancel", "reason"?}`입니다. 누르면 출장 상세로 보내 주세요.
- 대시보드 `forms`에 대기 중인 취소 요청이 더해지고 `breakdown.trip_cancel`로 나뉩니다([dashboard_frontend.md](dashboard_frontend.md)).

## MCP와의 관계

MCP(ChatGPT, Claude, Hermes)에서는 `trip_request`·`trip_cancel`·`trip_cancel_status`·`expense_request`·`purchase_request`·`approval_pending`·`approval_decide` 도구가 이 API를 부릅니다. 활동 기록의 출처는 `mcp`로 남습니다. MCP의 일반 레코드 수정으로는 승인상태를 바꿀 수 없고, 관리자 결정은 `approval_decide`로만 합니다.
