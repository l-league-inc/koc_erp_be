---
title: 홈 대시보드
audience: frontend
---

# 홈 대시보드

홈 화면 카드에 들어갈 숫자와 목록입니다. 숫자는 서버가 셉니다. 프론트는 다시 계산하지 말고 응답 값을 그대로 보여 주세요. 인증은 기존 JWT이고, 모든 API에 `workspace_id` 쿼리가 필요합니다.

메일 요약은 언어 모델을 부르므로 느릴 수 있습니다. 그래서 대시보드는 네 API로 나뉩니다. 화면을 열 때 네 개를 **동시에** 부르고, 카드마다 따로 로딩을 보여 주세요.

| API | 카드 | 멤버 | 소유자·관리자 |
|-----|------|------|----------------|
| `GET /api/v1/dashboard/summary` | 출근 인원, 휴가 인원, 확인이 필요한 항목 | 인원은 같음. 항목은 본인이 처리할 것만 | 전부 |
| `GET /api/v1/dashboard/activity` | 최근 활동(전체 멤버) | 전부 | 전부 |
| `GET /api/v1/dashboard/leave` | 임직원 연차 | 본인 연차만 | 전체 임직원 |
| `GET /api/v1/dashboard/mail` | 이메일 요약, 긴급 이메일 | 403 | 전부 |

멤버가 아닌 워크스페이스는 403, 없는 워크스페이스는 404입니다. 아직 만들어지지 않은 데이터베이스(예: 구매 요청)는 오류 없이 0건입니다.

## 유저 플로우

1. 홈을 열면 `summary`, `activity`, `leave`를 부릅니다. `summary.is_manager`가 `true`이면 `mail`도 부르고, 아니면 메일 카드를 숨깁니다.
2. 확인이 필요한 항목 카드에는 `pending.total`을 제목 옆에 두고, `pending.items`를 받은 순서대로 한 줄씩 그립니다. `count`가 0인 줄도 그대로 둡니다.
3. 줄을 누르면 해당 화면으로 갑니다.

   | key | 이동 |
   |-----|------|
   | `forms` | 휴가(`leave`)·지출 신청서(`expense_request`)·출장(`trip`)에서 `approval_status = 대기`인 행 |
   | `workbot_runs` | 워크봇 실행 목록의 확인 대기(`waiting`) 실행 |
   | `after_service` | A/S(`after_service`)에서 `handler`가 비어 있고 `status`가 종결·완료가 아닌 행 |
   | `purchase_requests` | 구매 요청(`purchase_request`)에서 `approval_status = 대기`인 행 |

4. 휴가·지출·구매 요청을 승인·반려하거나, 워크봇 실행을 확정하거나, A/S 담당자를 정한 뒤에는 `summary`를 다시 부릅니다. 워크스페이스 소켓의 `record` 변경 알림을 받을 때 다시 불러도 됩니다.
5. 메일 카드의 "다시 요약" 버튼은 `GET /mail?refresh=true`입니다. 버튼은 응답이 올 때까지 막아 두세요.

## 요약 `GET /summary`

```
GET /api/v1/dashboard/summary?workspace_id=1
```

```json
{
  "date": "2027-01-05",
  "is_manager": true,
  "attendance": {
    "employee_count": 12,
    "clocked_in_count": 8,
    "working_count": 7,
    "on_leave_count": 1,
    "on_leave": [
      {
        "employee_id": 31,
        "employee_title": "정휴가",
        "record_id": 402,
        "leave_type": "연차",
        "start_date": "2027-01-04",
        "end_date": "2027-01-06"
      }
    ]
  },
  "pending": {
    "total": 6,
    "items": [
      {"key": "forms", "label": "양식 제출 확인", "description": "휴가, 지출 신청서, 출장 신청, 출장 취소 요청이 확인을 기다립니다.", "count": 3, "breakdown": {"leave": 2, "expense": 1, "trip": 0, "trip_cancel": 0}},
      {"key": "workbot_runs", "label": "워크봇 실행 확정", "description": "확정해야 반영되는 실행 결과입니다.", "count": 1, "breakdown": null},
      {"key": "after_service", "label": "미처리 A/S 접수", "description": "담당자가 정해지지 않은 접수입니다.", "count": 1, "breakdown": null},
      {"key": "purchase_requests", "label": "구매 요청 승인", "description": "승인 후 발주를 진행할 수 있습니다.", "count": 1, "breakdown": null}
    ]
  }
}
```

### 출근·휴가 인원

| 필드 | 뜻 |
|------|----|
| `date` | 서버 기준 오늘(한국 시간) |
| `employee_count` | 퇴사자를 뺀 임직원 수. 휴직자는 포함 |
| `clocked_in_count` | 오늘 근무 기록에 출근시각이 있는 임직원 수. 이미 퇴근한 사람도 셉니다 |
| `working_count` | 그중 퇴근시각이 아직 없는 사람 |
| `on_leave_count` | 오늘이 `승인`된 휴가의 시작일~종료일 안에 드는 임직원 수. 종료일이 비어 있으면 시작일 하루입니다. 대기·반려는 세지 않습니다 |
| `on_leave` | 휴가 중인 임직원. 이름순 |

카드 문구 예: `출근 8 / 12명 · 근무 중 7명`, `휴가 1명`.

### 확인이 필요한 항목

| key | 세는 것 | 멤버 |
|-----|---------|------|
| `forms` | 휴가 + 지출 신청서 + 출장 신청 중 `대기`, 그리고 대기 중인 출장 취소 요청(`cancel_status`=`대기`). `breakdown.leave`, `breakdown.expense`, `breakdown.trip`, `breakdown.trip_cancel`로 나눠 줍니다 | 0 |
| `workbot_runs` | 이 워크스페이스 워크봇의 확인 대기 실행 | 내가 만든 워크봇 것만 |
| `after_service` | 처리담당(`handler`)이 없고 처리상태가 종결·완료가 아닌 A/S | 관리자와 같음 |
| `purchase_requests` | 구매 요청 중 `대기` | 0 |

`total`은 네 `count`의 합입니다. `label`과 `description`은 서버 문구이니 그대로 쓰세요. 지출 신청서·구매 요청의 칸과 승인 규칙은 [koc_pages_frontend.md](koc_pages_frontend.md#신청서-승인-규칙)에 있습니다.

## 최근 활동 `GET /activity`

```
GET /api/v1/dashboard/activity?workspace_id=1&limit=20
```

워크스페이스의 모든 레코드 생성·수정을 최신순으로 줍니다. 모든 멤버가 같은 목록을 봅니다. `limit`은 1~50이고 기본값은 20입니다. 범위를 벗어나면 422입니다. 지워진 레코드의 활동은 빠집니다.

```json
[
  {
    "id": 9812,
    "action": "updated",
    "source": "user",
    "created_at": "2027-01-05T09:41:12",
    "actor_id": 3,
    "actor_name": "이멤버",
    "record_id": 402,
    "record_title": "정휴가 휴가",
    "database_id": 3,
    "database_slug": "leave",
    "database_name": "휴가"
  }
]
```

| 필드 | 뜻 |
|------|----|
| `action` | `created` 만듦, `updated` 고침 |
| `source` | `user` 화면, `agent` 업무 대화, `mcp` 외부 에이전트 |
| `actor_name` | 비어 있으면 "시스템"으로 보여 주세요 |

문구 예: `이멤버님이 휴가 · 정휴가 휴가를 수정했습니다`. 무엇이 바뀌었는지는 여기 없습니다. 행을 누르면 레코드를 열고, 자세한 변경은 기존 `GET /api/v1/workspace/record/{record_id}/activity`로 봅니다.

## 임직원 연차 `GET /leave`

```
GET /api/v1/dashboard/leave?workspace_id=1
```

연차 행 하나(`mine`, `employees[]`, `low_remaining[]`의 항목)는 [leave_frontend.md](leave_frontend.md)의 `GET /balance` 응답과 같습니다.

```json
{
  "is_manager": true,
  "mine": {"employee_id": 1, "employee_title": "김대표", "total_days": 17, "used_days": 3, "pending_days": 0, "remaining_days": 14, "available_days": 14, "...": "..."},
  "employees": [{"employee_id": 2, "employee_title": "이멤버", "total_days": 15, "remaining_days": 2.5, "...": "..."}],
  "totals": {"total_days": 152, "used_days": 41, "pending_days": 3, "remaining_days": 111},
  "low_remaining": [{"employee_id": 2, "employee_title": "이멤버", "remaining_days": 2.5, "...": "..."}]
}
```

| 필드 | 멤버 | 소유자·관리자 |
|------|------|----------------|
| `mine` | 본인 연차. 로그인 계정과 이어진 임직원 행이 없으면 `null` | 같음 |
| `employees` | `[]` | 퇴사자를 뺀 전체. 이름순 |
| `totals` | `null` | 전체 합계 |
| `low_remaining` | `[]` | 총연차가 있고 잔여가 3일 미만인 사람 |

`mine`이 `null`이면 "임직원 정보에 사내 이메일을 등록하세요"를 보여 주세요. `hired_on_missing`이 `true`인 행에는 입사일 입력 안내를 붙입니다.

## 이메일 요약·긴급 메일 `GET /mail`

```
GET /api/v1/dashboard/mail?workspace_id=1
GET /api/v1/dashboard/mail?workspace_id=1&refresh=true
```

소유자·관리자만 볼 수 있습니다. 멤버는 403입니다. 메일 계정을 연결하고 연결 확인까지 마친 멤버만 나옵니다.

재료는 서버가 약 60초마다 받은편지함에서 가져와 보관한 메일 머리글입니다([mail_frontend.md](mail_frontend.md#도착-알림)). 계정을 연결하기 전 메일, 받은편지함 외 폴더, 30일이 지난 메일은 없습니다.

```json
{
  "date": "2027-01-05",
  "overall_summary": "견적 마감과 서버 장애 신고를 오늘 챙겨야 합니다.",
  "summary_stale": false,
  "summary_generated_at": "2027-01-05T09:30:02",
  "members": [
    {
      "user_id": 3,
      "name": "이멤버",
      "today_count": 7,
      "urgent_count": 1,
      "latest_subject": "회의록 공유",
      "latest_at": "2027-01-05T09:12:00",
      "summary": "서버 장애 신고가 들어왔고 회의록 공유 메일이 있습니다."
    }
  ],
  "urgent": [
    {
      "id": 551,
      "user_id": 3,
      "user_name": "이멤버",
      "uid": "12345",
      "folder": "INBOX",
      "subject": "서버 장애",
      "sender": "client@example.com",
      "sent_at": "2027-01-05T08:02:00",
      "snippet": "어제 밤부터 접속이 되지 않습니다..."
    }
  ]
}
```

| 필드 | 뜻 |
|------|----|
| `overall_summary` | 팀 전체 메일을 2~3문장으로 요약. 최근 24시간 메일이 없으면 `최근 24시간 동안 받은 메일이 없습니다.` |
| `members[].summary` | 그 멤버의 최근 24시간 메일 요약. 메일이 없거나 요약이 없으면 빈 문자열 |
| `members[].today_count`, `urgent_count` | 오늘 0시부터 받은 메일 수와 그중 긴급 메일 수 |
| `summary_stale` | 요약을 새로 만들지 못해 이전 요약을 돌려줬으면 `true` |
| `summary_generated_at` | 요약을 만든 시각 |
| `urgent` | 최근 7일 긴급 메일. 최신순, 최대 20건. 긴급 기준은 메일 알림과 같습니다 |

### 요약 갱신

- 요약은 언어 모델이 만들고 30분 동안 재사용합니다. 새 메일이 보관되면 30분이 지나지 않아도 다음 호출 때 다시 만듭니다.
- `refresh=true`면 바로 다시 만듭니다. 몇 초 걸릴 수 있습니다.
- 언어 모델 호출이 실패하면 오류 대신 이전 요약을 `summary_stale: true`로 줍니다. 이전 요약도 없으면 `overall_summary`가 `null`입니다. 이때는 "요약을 만들지 못했습니다" 문구와 다시 요약 버튼을 보여 주세요. 숫자와 긴급 목록은 정상입니다.
- 다른 관리자가 같은 순간에 요약을 만드는 중이면 이전 요약을 `summary_stale: true`로 줍니다.

### 긴급 메일 열기

`GET /api/v1/mail/messages/{uid}`는 **로그인한 사람의 메일함**만 엽니다. `urgent[].user_id`가 나와 같을 때만 상세로 이동하세요. 다른 멤버의 메일은 목록의 제목·보낸 사람·미리보기만 보여 줍니다.

## 구현 체크리스트

- 네 API를 동시에 부르고, 카드마다 로딩과 오류를 따로 처리한다.
- `is_manager`가 `false`이면 `mail`을 부르지 않고 메일 카드를 숨긴다.
- 확인이 필요한 항목은 받은 `items` 순서와 `label`·`description`을 그대로 쓴다.
- 승인·확정·담당자 지정 뒤에는 `summary`를 다시 부른다.
- 활동의 `actor_name`이 비어 있으면 "시스템"으로 보여 준다.
- 연차 `mine`이 `null`이면 임직원 이메일 등록 안내를 보여 준다.
- 메일 `summary_stale`이면 갱신 실패 표시를 붙이고, `overall_summary`가 `null`이면 요약 자리를 안내 문구로 바꾼다.
- 긴급 메일은 본인 메일만 상세로 연다.

## 비범위

- 날짜를 골라 지난 대시보드를 보는 기능. 기준일은 늘 서버의 오늘입니다.
- 실시간 숫자 푸시. 숫자가 바뀌어도 대시보드 전용 소켓 이벤트는 없습니다.
- 다른 멤버의 메일 본문 열람.
- 메일 읽음 여부. 보관한 머리글에는 읽음 상태를 다시 반영하지 않습니다.
