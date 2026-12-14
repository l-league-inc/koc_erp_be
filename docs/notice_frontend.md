---
title: 공지사항
audience: frontend
---

# 공지사항

회사 공지를 쓰고, 전 직원에게 알리고, 누가 읽었는지 셉니다. 경로 앞부분은 `/api/v1/notice`이고 인증은 기존 JWT입니다.

## 바뀐 점

- **직원용 조회도 로그인이 필요합니다.** 전에는 토큰 없이도 `GET /notice`가 열렸습니다. 이제 토큰이 없으면 401입니다.
- 쓰기 권한이 시스템 관리자에서 **시스템 관리자 + KOC 워크스페이스 소유자·관리자**로 넓어졌습니다. 권한이 없으면 403입니다(전에는 401).
- 목록 정렬이 고정 공지 먼저, 그다음 최신순입니다. 최신순은 게시일(`published_at`) 기준입니다.
- 응답에 `is_read`, `read_count`, `target_count`, `is_pinned`, `send_notification`, `require_confirm`, `published_at`이 생겼습니다.
- 공지를 만들면 `user`에 작성자 id가 들어갑니다.

## API

| API | 누가 | 하는 일 |
|-----|------|---------|
| `GET /notice` | 로그인한 사용자 | 공개 공지 목록 |
| `GET /notice/unread-count` | 로그인한 사용자 | 안 읽은 공개 공지 수 |
| `GET /notice/{id}` | 로그인한 사용자 | 상세. 조회수 +1, 읽음 처리는 하지 않음 |
| `POST /notice/{id}/read` | 로그인한 사용자 | 읽음 처리. 본문 없음 |
| `GET /notice/admin` | 관리자 | 비공개를 포함한 목록 |
| `POST /notice/admin` | 관리자 | 만들기 |
| `GET·PATCH·DELETE /notice/admin/{id}` | 관리자 | 상세·수정·삭제 |

### 관리자 판정

쓰기 버튼은 아래 중 하나면 보여 주세요. 서버도 같은 기준으로 막습니다.

- `GET /api/v1/auth/me`의 `permission_type`이 `admin`
- `GET /api/v1/workspace` 목록에서 `slug`가 `koc`인 항목의 `role`이 `owner` 또는 `admin`

다른 워크스페이스의 소유자·관리자 역할은 인정하지 않습니다.

### 목록 필터

| 쿼리 | 값 | 화면 |
|------|----|------|
| `type` | `notice`, `urgent`, `event` | 공지, 긴급, 행사 칩 |
| `is_read` | `false` | 안 읽음 칩 |
| `hidden` | `true` | 임시 저장. **`/admin`에서만** 받습니다 |
| `page`, `page_size` | | 기존 페이지네이션과 같음 |

`GET /notice`에 `hidden=true`를 보내도 무시하고 공개 공지만 돌려줍니다. 관리자가 불러도 같습니다. 비공개 공지의 상세와 읽음 처리는 404입니다.

"임시 저장 2"의 숫자는 `GET /notice/admin?hidden=true&page_size=1`의 `totalCnt`입니다.

### 공지 항목

```json
{
  "id": 12,
  "type": "urgent",
  "title": "12월 24일(화) 오후 전산 점검 안내",
  "content": "14:00~18:00 ERP·메일 연동이 멈춥니다.",
  "render": "editor",
  "user": 3,
  "hidden": false,
  "is_pinned": true,
  "send_notification": true,
  "require_confirm": true,
  "is_notification_sent": true,
  "view_count": 7,
  "is_read": false,
  "read_count": 3,
  "target_count": 5,
  "published_at": "2026-12-14T10:00:00",
  "created_at": "2026-12-14T10:00:00",
  "updated_at": "2026-12-14T10:00:00",
  "deleted_at": null
}
```

- `is_read`는 로그인한 사용자 기준입니다.
- "10분 전" 같은 시각은 `created_at`이 아니라 **`published_at`**으로 보여 주세요. 처음 공개될 때 서버가 기록하고, 숨겼다가 다시 공개해도 바뀌지 않습니다. 요청으로 보내도 무시합니다.
- 임시 저장 공지는 `published_at`이 `null`입니다. 관리자 목록에서는 `created_at`을 보여 주세요. 정렬도 이 값으로 합니다.
- "읽음 3/5"는 `read_count`/`target_count`입니다. 둘 다 지금 활성 상태인 직원만 셉니다. 퇴사·정지된 사람은 양쪽에서 빠집니다.

### 읽음 처리 응답

```json
{ "notice_id": 12, "is_read": true, "unread_count": 0 }
```

`unread_count`로 사이드바 뱃지를 바로 바꾸면 됩니다. 여러 번 불러도 결과가 같습니다.

## 화면별 흐름

### ① 홈 배너와 카드

1. 사이드바 뱃지는 `GET /notice/unread-count`입니다.
2. 배너와 카드는 `GET /notice?is_read=false`로 채웁니다. 긴급만 띄우려면 `type=urgent`를 더합니다.
3. "확인했어요"를 누르면 `POST /notice/{id}/read`를 부르고 배너와 카드를 닫습니다.

### ② 공지사항 페이지

1. 목록은 받은 순서대로 그립니다. 다시 정렬하지 마세요.
2. 공지를 열면 `GET /notice/{id}`를 부릅니다.
3. `require_confirm`이 `false`면 열 때 바로 `POST /notice/{id}/read`를 부릅니다. `true`면 "확인했어요" 버튼을 보여 주고, **눌렀을 때만** 부릅니다. 그래야 `read_count`가 확인한 사람 수가 됩니다.

### ③ 공지 쓰기

| 화면 | 보낼 값 | 비우면 |
|------|---------|--------|
| 공지·긴급·행사 | `type` | `notice` |
| 맨 위에 고정 | `is_pinned` | `false` |
| 전 직원에게 알림 보내기 | `send_notification` | `true` |
| 확인했어요 받기 | `require_confirm` | 긴급이면 `true`, 아니면 `false` |
| 임시 저장 | `hidden: true` | — |
| 게시하기 | `hidden: false` | `false` |

```json
{
  "type": "urgent",
  "title": "12월 24일(화) 오후 전산 점검 안내",
  "content": "14:00~18:00 ERP·메일 연동이 멈춥니다.",
  "is_pinned": true,
  "send_notification": true,
  "hidden": false
}
```

- 임시 저장한 공지는 `PATCH /notice/admin/{id}`에 `{"hidden": false}`를 보내 게시합니다.
- `require_confirm`의 긴급 기본값은 **만들 때만** 들어갑니다. 수정하면서 `type`을 긴급으로 바꿀 때는 `require_confirm`도 같이 보내 주세요.

## 알림

공개로 만들거나 비공개에서 공개로 바꿀 때 `send_notification`이 `true`면 활성 직원 모두에게 알림이 갑니다. 작성자도 받습니다.

```json
{ "kind": "notice", "notice_id": 12, "notice_type": "urgent" }
```

- 문구는 `[긴급공지] 제목`이고 200자에서 자릅니다.
- 알림은 공지마다 한 번만 갑니다. 다시 숨겼다가 공개해도 또 보내지 않습니다.
- 알림을 끄고 게시한 공지는 나중에 `send_notification`을 `true`로 바꾸면 그때 갑니다.
- 알림을 누르면 `metadata.notice_id`로 공지를 엽니다. 그 사이 숨기거나 지운 공지는 404이니 안내 문구를 보여 주세요.
- 알림 읽음과 공지 읽음은 따로입니다. 알림을 읽어도 공지의 `is_read`는 바뀌지 않습니다.
- 알림 목록(`GET /api/v1/notification`)에도 쌓입니다.

### 실시간 알림

접속 중인 사용자는 기존 알림 소켓 `ws/notification/{user_id}/`으로 바로 받습니다. 연결과 인증은 [mail_frontend.md](mail_frontend.md)의 알림 소켓과 같습니다.

```json
{
  "type": "new_notification",
  "has_unread": true,
  "notification": {
    "id": 87,
    "message": "[긴급공지] 12월 24일(화) 오후 전산 점검 안내",
    "is_read": false,
    "created_at": "2026-12-14T10:00:00",
    "metadata": { "kind": "notice", "notice_id": 12, "notice_type": "urgent" }
  }
}
```

- `notification`은 알림 목록 항목과 같은 모양입니다. 지금 쓰는 `new_notification` 처리로 알림 목록과 종 뱃지는 그대로 갱신됩니다.
- `metadata.kind`가 `notice`면 `GET /notice/unread-count`와 공지 목록을 다시 불러 사이드바 뱃지와 홈 배너를 갱신해 주세요. 이 처리는 새로 붙여야 합니다.
- `send_notification`을 끄고 게시한 공지는 소켓으로도 오지 않습니다.
- 소켓이 끊긴 동안 올라온 공지는 다시 보내지 않습니다. 다시 연결되면 위 두 API를 다시 불러 주세요.

## 오류

| 상태 | 뜻 |
|------|----|
| 401 | 로그인하지 않음 |
| 403 | 공지를 관리할 권한이 없음 |
| 404 | 없거나 지운 공지, 직원용 API에서 비공개 공지 |

## 참고

이 기능을 배포하기 전에 올린 공지는 모두 안 읽음으로 시작합니다. 그중 공개된 공지의 `published_at`은 작성일로 채웁니다.
