---
title: 메일 연동
audience: frontend
---

# 메일 연동

유저마다 Daum 또는 Naver 메일 아이디와 앱 비밀번호를 등록하면 IMAP으로 메일을 읽고 SMTP로 보냅니다. 등록할 때 `provider`로 `daum` 또는 `naver`를 고릅니다. 비우면 `daum`입니다. 계정당 제공자는 하나이고, 다시 등록하면 그 제공자로 바뀝니다. 앱 비밀번호는 AES로 암호화해 저장하고, API 응답에는 넣지 않습니다. 인증은 기존 JWT입니다.

Daum은 `imap.daum.net:993`(SSL), `smtp.daum.net:465`(SSL)입니다. Naver는 `imap.naver.com:993`(SSL), `smtp.naver.com:587`(TLS)입니다. Naver에서 TLS를 쓸 수 없으면 `smtp.naver.com:465`(SSL)로 연결합니다.

## 유저 플로우

1. 설정 화면에서 `GET /api/v1/mail/account`로 연결 여부를 그립니다. `configured`가 false면 등록 폼을 보여 줍니다.
2. 제공자, 아이디, 앱 비밀번호를 `PUT /api/v1/mail/account`로 보냅니다. 서버가 IMAP·SMTP 연결을 확인한 뒤 저장합니다. 실패하면 400/502와 안내 문구입니다.
3. 목록은 `GET /api/v1/mail/messages`입니다. 상세는 `GET /api/v1/mail/messages/{uid}`입니다. 첨부와 본문 속 이미지는 `GET /api/v1/mail/messages/{uid}/attachments/{part_id}`로 받습니다.
4. 바로 보내려면 `POST /api/v1/mail/send`입니다. 받은 메일의 첨부와 회사 문서함 파일도 붙일 수 있습니다. PC에서 고른 파일을 붙이면 `POST /api/v1/mail/send/files`를 씁니다.
5. 답장은 `POST /api/v1/mail/messages/{uid}/reply-draft`로 AI 초안을 받아 편집 화면에 채우고, 사용자가 확인한 뒤 `POST /send`에 `in_reply_to`와 함께 보냅니다. 초안 API는 발송하지 않습니다.
6. 보낸 메일함은 목록과 상세에 `folder=sent`를 넣습니다.
7. 회사 대표 메일로 보내려면 `POST /send`에 `send_as: "representative"`를 넣습니다. 계정 응답의 `representatives`에 있는 사람만 됩니다. [대표 메일로 보내기](#대표-메일로-보내기)
8. 연결 해제는 `DELETE /api/v1/mail/account`입니다. 204면 설정 화면을 비웁니다.
9. 업무 대화에서 메일 확인·회신을 하면 고정 스킬 `mail`이 절차를 따릅니다. 발송은 초안(`send_mail`)이고, 사용자가 확정한 뒤에만 나갑니다.
10. 서버가 약 60초마다 받은편지함의 새 메일을 확인합니다. 도착하면 기존 알림으로 옵니다. 제목과 앞부분으로 중요도를 `urgent`(긴급), `normal`(보통), `low`(낮음)으로 나눕니다. 알림 문구는 `[긴급] 제목 · 보낸 사람`처럼 중요도 한글이 앞에 붙습니다.
11. 계정 응답의 `notify_importances`가 받을 범위입니다. 기본은 셋 다입니다. 긴급과 보통만 받으려면 `PUT /api/v1/mail/account/notify`에 `["urgent", "normal"]`을 보냅니다. 범위를 벗어난 메일은 알림을 만들지 않고 받은 것으로 처리합니다.

## API

기본 경로는 `/api/v1/mail`입니다.

- `GET /account` 연결 상태. 비밀번호 없음. `notify_importances` 포함
- `PUT /account` 제공자·아이디·앱 비밀번호 저장과 연결 확인. `provider`는 `daum` 또는 `naver`
- `PUT /account/notify` 알림 수신 범위. `importances`는 `urgent`, `normal`, `low`
- `DELETE /account` 연결 해제. 204
- `GET`·`PUT`·`DELETE /representative?workspace_id=` 회사 대표 메일 설정. 소유자·관리자만. [대표 메일로 보내기](#대표-메일로-보내기)
- `GET /messages` 목록. 쿼리 `folder`(기본 `INBOX`), `limit`(기본 20, 최대 50), `unread_only`
- `GET /search` 보낸 사람·제목·기간으로 메일 찾기. [메일 검색](#메일-검색)
- `GET /messages/{uid}` 본문, 원본 HTML·텍스트, 첨부 목록. 쿼리 `folder`
- `GET /messages/{uid}/attachments/{part_id}` 첨부 원본 파일. 쿼리 `folder`
- `POST /messages/{uid}/attachments/{part_id}/link` 로그인 없이 첨부를 받는 30분짜리 링크(주로 MCP용). [첨부 다운로드 링크](#첨부-다운로드-링크)
- `POST /messages/{uid}/reply-draft` AI 답장 초안. 저장·발송하지 않음
- `GET /folders` 메일함 폴더 목록. 보낸편지함으로 쓰는 폴더는 `role`이 `sent`
- `folder`는 메일 서버의 폴더 이름입니다. 공백과 한글은 URL 인코딩만 해서 그대로 보냅니다(`Sent%20Messages`). 서버에 없는 폴더는 400 `메일함 폴더를 열 수 없습니다.`입니다. 보낸편지함은 제공자마다 이름이 달라 공통 값 `sent`(소문자)를 씁니다. 목록·상세·첨부·답장에서 모두 됩니다. 찾지 못하면 400 `보낸편지함을 찾을 수 없습니다.`입니다.
- 이름 그대로 열리지 않으면 서버 폴더 목록에서 띄어쓰기·대소문자만 다른 폴더를 엽니다. `보낸편지함`, `Sent Messages`처럼 보낸편지함 별칭을 넣어도 실제 보낸편지함을 엽니다.
- `POST /send` 즉시 발송(JSON). 받은 메일 첨부·문서함 파일·업로드 링크로 올린 PC 파일을 `attachments`로 지정
- `POST /send/files` 즉시 발송(multipart). PC 파일 올리기. `attachments`와 함께 쓸 수 있음
- `POST /upload-link`, `GET /uploads` 메일 첨부용 PC 파일 업로드 링크(주로 MCP용). [PC 파일 업로드 링크](#pc-파일-업로드-링크)

### 계정 등록

요청:

```json
{
  "provider": "naver",
  "username": "example",
  "app_password": "app-password"
}
```

`provider`를 빼면 `daum`입니다. `gmail`처럼 모르는 값은 400입니다. `username`은 로그인 아이디 또는 전체 주소입니다. Daum은 `@daum.net` / `@hanmail.net`, Naver는 `@naver.com`입니다. 아이디만 있으면 발신 주소는 Daum `@daum.net`, Naver `@naver.com`입니다.

응답:

```json
{
  "configured": true,
  "provider": "naver",
  "username": "example",
  "username_masked": "ex***",
  "is_verified": true,
  "last_verified_at": "2026-11-11T04:00:00+00:00",
  "last_error": "",
  "notify_importances": ["urgent", "normal", "low"],
  "attachment_limits": { "max_count": 20, "max_total_bytes": 26214400 },
  "representatives": [
    { "workspace_id": 1, "workspace_name": "KOC", "address": "ceo@example.com", "sender_name": "홍길동" }
  ]
}
```

`representatives`는 내가 보낼 수 있는 회사 대표 메일입니다. 없으면 빈 배열입니다. 본인 계정을 연결하지 않았어도(`configured` false) 값이 있을 수 있습니다.

`attachment_limits`는 발송 첨부 한도입니다. 화면 안내와 미리 막기에 이 값을 쓰고 숫자를 따로 적지 않습니다.

미연결 응답은 `configured`가 false이고 `username`·`username_masked`가 빈 문자열입니다. `notify_importances`는 기본값 세 개입니다.

### 도착 알림

받은편지함을 약 60초마다 확인합니다. 계정을 처음 연결한 뒤 첫 확인은 그때까지의 메일을 알리지 않고 위치만 기억합니다. 그 다음에 도착한 메일만 알립니다.

확인할 때 가져온 메일의 머리글(제목, 보낸 사람, 보낸 시각, 본문 앞 400바이트, 중요도)은 서버에 30일 동안 보관합니다. 첫 확인 때는 최근 20통도 알림 없이 보관합니다. 알림 수신 범위(`notify_importances`)와 상관없이 모두 보관합니다. 이 보관분이 대시보드의 멤버별 메일 요약과 긴급 메일 목록(`GET /api/v1/dashboard/mail`)의 재료입니다. 계약은 [dashboard_frontend.md](dashboard_frontend.md)에 있습니다. 메일 목록·상세 화면은 지금처럼 메일 서버에서 바로 읽습니다.

중요도는 제목과 본문 앞부분입니다.

- `urgent`: 긴급, 오늘 마감, 장애, 서버 다운, 클레임, 계약 해지, 미수, 연체, 독촉처럼 바로 볼 일
- `low`: noreply, 뉴스레터, 수신거부, 광고메일, 프로모션
- `normal`: 그 외 업무 메일. 견적, 회신, 회의가 여기 있습니다

알림 목록 API와 함께, 로그인 사용자는 알림 소켓으로 같은 건을 바로 받습니다.

연결은 `wss://{API호스트}/ws/notification/{user_id}/`입니다. 페이지가 `http`이면 `ws`입니다. `{user_id}`는 로그인한 사용자 id이고, 다른 사용자 id면 서버가 연결을 닫습니다. 인증은 워크스페이스 소켓과 같이 쿠키 `access`입니다. `Authorization` 헤더는 보지 않습니다.

연결되면 `user_connected`가 한 번 옵니다. 그 다음 새 메일은 `new_notification`입니다. `notification`은 알림 목록 항목과 같고, 목록을 다시 조회하지 않고 그대로 붙이면 됩니다. 누르면 `metadata.uid`로 `GET /messages/{uid}`를 엽니다.

```json
{
  "type": "new_notification",
  "has_unread": true,
  "notification": {
    "id": 40,
    "message": "[긴급] 오늘 마감 견적 · client@example.com",
    "is_read": false,
    "created_at": "2026-11-26T15:40:00",
    "metadata": {
      "kind": "mail",
      "importance": "urgent",
      "uid": "12345",
      "folder": "INBOX",
      "subject": "오늘 마감 견적",
      "sender": "client@example.com"
    }
  }
}
```

`metadata`만 보면 아래와 같습니다.

```json
{
  "kind": "mail",
  "importance": "urgent",
  "uid": "12345",
  "folder": "INBOX",
  "subject": "오늘 마감 견적",
  "sender": "client@example.com"
}
```

수신 범위 변경:

```json
{ "importances": ["urgent", "normal"] }
```

모르는 값이나 빈 배열은 400입니다. 고른 순서대로 저장됩니다.

### 메일 목록·상세

목록 항목:

```json
{
  "uid": "12345",
  "folder": "INBOX",
  "subject": "견적 요청",
  "sender": "client@example.com",
  "to": "me@daum.net",
  "date": "2026-11-11T01:00:00+00:00",
  "flags": ["unseen"],
  "snippet": "본문 앞부분"
}
```

#### 메일 검색

`GET /search?sender=김철수&subject=견적&start_date=2026-12-01&end_date=2026-12-24`

| 쿼리 | 뜻 |
|------|----|
| `sender` | 보낸 사람 이름이나 주소의 일부. 200자까지 |
| `subject` | 제목의 일부. 200자까지 |
| `start_date`, `end_date` | `YYYY-MM-DD`. 두 날짜를 모두 포함합니다. 메일함에 들어온 날짜(한국 시간) 기준입니다 |
| `folder` | 기본 `INBOX`. 보낸편지함은 `sent`. 한 번에 한 폴더만 찾습니다 |
| `limit` | 기본 20, 최대 50 |
| `before_uid` | 이어서 찾을 때 앞 응답의 `next_before_uid` |

```json
{
  "items": [
    {
      "uid": "12345",
      "folder": "INBOX",
      "subject": "12월 견적 요청",
      "sender": "김철수 <kim@client.co.kr>",
      "to": "me@naver.com",
      "date": "2026-12-10T00:10:00+09:00",
      "flags": ["seen"],
      "snippet": "본문 앞부분"
    }
  ],
  "next_before_uid": 10877
}
```

- `sender`, `subject`, `start_date`, `end_date` 중 하나는 있어야 합니다. 여러 개면 모두 맞는 메일만 옵니다. 본문은 찾지 않습니다.
- 대소문자와 띄어쓰기는 구분하지 않습니다. `세금계산서`로 `세금 계산서`도 찾습니다.
- `items`는 최근 순이고 항목은 메일 목록과 같습니다.
- `next_before_uid`가 null이 아니면 아직 보지 않은 메일이 남은 것입니다. 한 번에 최근 2,000통(또는 약 10초)까지만 확인하므로 `items`가 비어 있어도 값이 있을 수 있습니다. 이때 "결과 없음" 대신 "더 찾기"를 보여 주고, 같은 조건에 `before_uid`로 넣어 다시 부릅니다.
- 오류: 400 `보낸 사람, 제목, 기간 중 하나는 필요합니다.` / `시작일은 종료일보다 늦을 수 없습니다.`, 422 날짜 형식, 502 `메일을 검색하지 못했습니다.`

#### 폴더 목록 `GET /folders`

```json
[
  {"name": "INBOX", "role": "inbox", "selectable": true, "flags": ["hasnochildren"]},
  {"name": "보낸편지함", "role": "sent", "selectable": true, "flags": ["hasnochildren"]},
  {"name": "임시보관함", "role": "drafts", "selectable": true, "flags": ["drafts", "hasnochildren"]}
]
```

- `name`은 사람이 읽는 이름입니다(한글 이름은 풀어서 줍니다). 목록·상세의 `folder`에 그대로 넣습니다.
- `role`: `inbox`, `sent`(발송 사본을 넣고 `folder=sent`로 열리는 폴더), `drafts`, `trash`, `junk`, 그 밖은 `""`.
- `selectable`이 false면 하위 폴더만 담는 폴더라 열 수 없습니다.

보낸 메일함 목록은 `sender`가 나이므로 `to`를 보여 줍니다. `folder`에는 요청한 값(`sent`)이 그대로 오니, 상세와 첨부를 부를 때 그대로 넘깁니다. `uid`는 폴더마다 따로라 `folder`와 함께 써야 합니다.

상세는 목록 필드에 `cc`, `body`, `html`, `text`, `attachments`가 추가됩니다. `flags`는 `seen`, `unseen`, `flagged`입니다. 상세를 열어도 읽음 표시는 바뀌지 않습니다.

```json
{
  "uid": "12345",
  "folder": "INBOX",
  "subject": "견적 요청",
  "sender": "client@example.com",
  "to": "me@daum.net",
  "cc": "",
  "date": "2026-11-11T01:00:00+00:00",
  "flags": ["seen"],
  "body": "안녕하세요 견적 부탁드립니다",
  "html": "<p>안녕하세요</p><img src=\"cid:logo@client\">",
  "text": "안녕하세요\n견적 부탁드립니다\n",
  "attachments": [
    {
      "part_id": "1.2.2",
      "filename": "part-1.2.2.png",
      "content_type": "image/png",
      "size": 10240,
      "inline": true,
      "content_id": "logo@client"
    },
    {
      "part_id": "2",
      "filename": "견적 요청서.pdf",
      "content_type": "application/pdf",
      "size": 482113,
      "inline": false,
      "content_id": null
    }
  ]
}
```

| 필드 | 뜻 |
|------|----|
| `body` | AI용 정리 본문입니다. 평문이 있으면 평문, 없으면 HTML 태그를 지운 글이고 2만 자에서 자릅니다. 화면 표시용이 아닙니다. |
| `html` | 원본 `text/html` 파트입니다. 전송 인코딩(base64·quoted-printable)과 문자셋(EUC-KR 등)만 풀어 UTF-8로 줍니다. 태그를 지우거나 자르지 않습니다. 없으면 빈 문자열입니다. |
| `text` | 원본 `text/plain` 파트입니다. 규칙은 `html`과 같습니다. 없으면 빈 문자열입니다. |
| `attachments[].part_id` | 다운로드 경로에 넣는 파트 번호입니다(IMAP 섹션 번호, 예 `2`, `1.2.2`). |
| `attachments[].filename` | 디코딩한 파일명입니다. 이름이 없는 파트는 `part-{part_id}.{확장자}`입니다. |
| `attachments[].size` | 디코딩한 바이트 수입니다. |
| `attachments[].inline` | 본문 속에 넣는 파트면 true입니다. |
| `attachments[].content_id` | `Content-ID`에서 `<>`를 뺀 값입니다. 없으면 null입니다. |

본문 파트로 쓴 첫 `text/html`·`text/plain`은 `attachments`에 넣지 않습니다. 첨부로 붙은 텍스트 파일(`Content-Disposition: attachment`)과 전달된 메일(`message/rfc822`, `.eml`)은 `attachments`에 있습니다.

#### 화면 표시

- `html`이 있으면 그것을 그리고, 없으면 `text`를 줄바꿈을 살려 그립니다.
- `html`은 외부 메일 원문이라 스크립트가 들어 있을 수 있습니다. DOMPurify 등으로 정리하거나 `sandbox` iframe(`allow-scripts` 없이)으로 그립니다. 앱 DOM에 그대로 `innerHTML` 하지 않습니다.
- `src="cid:…"` 이미지는 `content_id`가 같은 첨부를 다운로드 API로 받아 `URL.createObjectURL(blob)`로 바꿉니다. 다운로드 API는 JWT 헤더가 필요해서 `<img src>`에 경로를 바로 넣을 수 없습니다.
- `inline`이 false인 항목은 첨부 목록으로 보여 줍니다. `inline`이 true여도 본문에 `cid:`로 쓰이지 않은 항목은 첨부 목록에 함께 두면 빠지는 파일이 없습니다.

### 첨부 내려받기

`GET /messages/{uid}/attachments/{part_id}?folder=INBOX`는 JWT로 인증하고 파트 원본 바이트를 돌려줍니다.

- `Content-Type`: 파트 형식입니다. 텍스트 파트는 원래 `charset`이 붙습니다.
- `Content-Disposition`: `attachment; filename="<ASCII 대체 이름>"; filename*=UTF-8''<퍼센트 인코딩 이름>`. 한글 파일명은 `filename*`를 읽습니다.
- `X-Content-Type-Options: nosniff`, `Cache-Control: private, max-age=300`
- `part_id` 형식이 틀리면 400 `첨부 번호가 올바르지 않습니다.`, 그런 파트가 없으면 404 `첨부를 찾을 수 없습니다.`입니다.

호출마다 메일 원문 전체를 IMAP으로 다시 받습니다. 큰 첨부가 여럿이면 화면에서 필요할 때만 부릅니다.

#### 첨부 다운로드 링크

ChatGPT·Claude 같은 MCP 연결은 파일 바이트를 받을 수 없어서 링크를 씁니다. 앱 화면은 지금처럼 위의 다운로드 API를 쓰면 됩니다.

`POST /messages/{uid}/attachments/{part_id}/link?folder=INBOX` (JWT, 본문 없음)

```json
{
  "url": "https://api.koc-erp.co.kr/media/mail-attachment/<token>",
  "expires_in": 1800,
  "filename": "견적 요청서.pdf",
  "content_type": "application/pdf",
  "size": 482113
}
```

- `url`은 로그인 없이 열리고, 30분 동안 여러 번 받을 수 있습니다. 가진 사람은 누구나 그 파일을 받을 수 있습니다.
- 파일은 저장소에 복사하지 않습니다. 링크를 열 때마다 본인 메일함에서 다시 가져오므로, 그 사이 메일을 지우거나 옮기면 404입니다.
- 받는 파일은 항상 첨부(`Content-Disposition: attachment`)입니다. `filename`은 파일 이름에 쓸 수 없는 글자와 따옴표를 `_`로 바꾼 이름입니다.
- 만료된 링크는 410, 바뀐 링크는 400, 퇴사·정지된 계정의 링크는 403이고 안내 페이지가 열립니다. 없는 첨부는 링크를 만들 때 404입니다.

### 답장

`POST /messages/{uid}/reply-draft`. 모든 값이 선택이고, 본문은 `{}`라도 보냅니다.

```json
{ "folder": "INBOX", "instruction": "금요일까지 견적 보내겠다고 해줘", "reply_all": false, "model": "" }
```

응답:

```json
{
  "to": ["client@example.com"],
  "cc": [],
  "subject": "Re: 견적 요청",
  "body": "안녕하세요. 요청하신 견적은 금요일까지 보내 드리겠습니다.\n\n홍길동",
  "in_reply_to": { "uid": "12345", "folder": "INBOX" }
}
```

- 받는 사람은 원본의 `Reply-To`, 없으면 보낸 사람입니다. 보낸 메일함의 메일이면 원래 받는 사람입니다. `reply_all`이 true면 원본의 받는 사람과 참조를 `cc`에 넣고 내 주소는 뺍니다.
- 제목에 이미 `Re:`가 있으면 더 붙이지 않습니다.
- 본문만 언어 모델이 씁니다. 원본 인용은 넣지 않으니 필요하면 화면이 붙입니다. `instruction`은 2,000자까지입니다.
- 초안은 서버에 저장하지 않습니다. 다시 부르면 새로 씁니다. 수 초에서 수십 초 걸립니다.
- 오류: 400 `답장할 주소를 찾을 수 없습니다.`, 404 `메일을 찾을 수 없습니다.`, 502 언어 모델 실패, 503 언어 모델 키 없음.

보낼 때는 응답의 `in_reply_to`를 `POST /send`(또는 `/send/files`의 `payload`)에 그대로 넣습니다. 서버가 원본의 `Message-ID`로 `In-Reply-To`와 `References`를 넣어 상대 메일함에서도 같은 대화로 묶입니다. AI 없이 직접 쓴 답장도 `in_reply_to`만 넣으면 됩니다. 원본에 `Message-ID`가 없으면 머리글 없이 보내고, 원본이 지워졌으면 404 `답장할 원본 메일을 찾을 수 없습니다.`이고 보내지 않습니다.

### 발송

요청:

```json
{
  "to": ["client@example.com"],
  "subject": "회신드립니다",
  "body": "확인했습니다.",
  "cc": [],
  "bcc": [],
  "attachments": [
    { "source": "mail", "uid": "12345", "folder": "INBOX", "part_id": "2" },
    { "source": "document", "workspace_id": 1, "file_id": 87 }
  ],
  "in_reply_to": { "uid": "12345", "folder": "INBOX" }
}
```

응답:

```json
{
  "sender": "example@naver.com",
  "to": ["client@example.com"],
  "cc": [],
  "bcc": [],
  "subject": "회신드립니다",
  "attachments": [
    { "filename": "견적 요청서.pdf", "content_type": "application/pdf", "size": 482113 },
    { "filename": "회사소개서.pdf", "content_type": "application/pdf", "size": 1203311 }
  ],
  "saved_to_sent": true,
  "sent_folder": "보낸편지함",
  "sent_error": ""
}
```

`attachments`와 `in_reply_to`는 선택입니다. 빼면 첨부 없는 새 메일입니다.

보낸 메일은 메일 서버의 보낸편지함에 저장합니다(견적서·수리내역서·업무 대화 발송 포함). 서버가 이미 저장한 메일은 다시 넣지 않습니다. 저장에 실패해도 메일은 나간 것이라 응답은 200이고 `saved_to_sent`만 false입니다. 이때 다시 보내지 않고 "보냈지만 보낸 메일함에 저장하지 못했습니다"라고 안내합니다.

- `sent_folder`: 사본을 넣은 폴더 이름. 저장하지 못했으면 `""`.
- `sent_error`: 저장하지 못한 이유. 저장했으면 `""`. 예: `보낸편지함을 찾을 수 없습니다.`, `메일 서버가 보낸편지함 저장을 거절했습니다.`
- 보낸편지함은 서버의 `\Sent` 표시를 먼저 보고, 없으면 `보낸편지함`, `보낸메일함`, `Sent Messages`, `Sent`, `Sent Items`, `Sent Mail` 순으로 찾습니다(띄어쓰기·대소문자 무시, `INBOX.Sent`처럼 하위 폴더도). 첫 후보가 열리지 않거나 저장을 거절하면 다음 후보에 넣습니다.
- 목록·상세·발송이 성공하면 계정의 지난 `last_error`를 지웁니다.

#### 대표 메일로 보내기

워크스페이스마다 회사 대표 메일을 하나 등록하고, 직원이 본인 계정 대신 그 주소로 보냅니다. 직원의 메일 계정은 지금처럼 하나입니다.

발송 요청에 두 값을 더합니다. `/send`, `/send/files`의 `payload`, 견적서 발송이 같습니다. 수리내역서 발송은 `send_as`만 넣습니다.

```json
{ "send_as": "representative", "workspace_id": 1 }
```

- `send_as`: `me`(기본, 본인 계정) 또는 `representative`(대표 메일).
- `workspace_id`: 계정 응답 `representatives`의 값입니다. 항목이 하나면 빼도 됩니다.
- 보낼 수 있는 사람은 소유자, 관리자, 그리고 관리자가 발송 권한을 준 직원입니다. 보낼 때마다 다시 확인합니다.
- 본인 메일 계정이 없어도 보낼 수 있습니다. 다만 답장(`in_reply_to`)과 받은 메일의 첨부(`source: mail`)는 본인 메일함에서 가져오므로 본인 계정이 필요합니다.
- 응답 `sender`가 대표 주소이고, 사본은 대표 메일의 보낸편지함에 들어갑니다.
- 대표 메일의 받은편지함과 보낸편지함은 API로 읽을 수 없습니다. 도착 알림과 메일 요약에도 넣지 않습니다.
- 누가 보냈는지(받는 사람·참조·숨은 참조·제목·첨부 이름·결과)를 서버가 남깁니다. 지금은 Django 관리자 화면의 **Representative mail logs**에서만 봅니다.

| 상태 | 문구 | 경우 |
|------|------|------|
| 400 | `대표 메일이 등록되어 있지 않습니다. …` | 등록 전 |
| 400 | `보낼 수 있는 대표 메일이 여러 개입니다. workspace_id를 지정하세요.` | 여러 워크스페이스에 권한이 있음 |
| 403 | `대표 메일로 보낼 권한이 없습니다. …` | 발송 권한 없음 |

##### 대표 메일 설정

`PUT /representative?workspace_id=1` (소유자·관리자만, 그 밖에는 403)

```json
{
  "provider": "custom",
  "address": "ceo@example.com",
  "sender_name": "홍길동",
  "username": "",
  "app_password": "app-password",
  "smtp_host": "smtp.example.com",
  "smtp_port": 465,
  "imap_host": "imap.example.com",
  "sender_ids": [12, 15]
}
```

| 필드 | 뜻 |
|------|----|
| `provider` | `custom`은 회사 도메인 메일이고 서버 주소를 직접 넣습니다. `daum`, `naver`는 서버 주소가 필요 없습니다 |
| `address`, `sender_name` | 받는 사람에게 보이는 주소와 이름 |
| `username` | 로그인 아이디. 비우면 `address` |
| `app_password` | 넣으면 IMAP·SMTP 연결을 확인한 뒤 저장합니다. 등록한 뒤 이름이나 권한만 바꿀 때는 비웁니다. 서버나 로그인 아이디를 바꾸면 다시 넣어야 합니다 |
| `smtp_port` | `465`(SSL) 또는 `587`(STARTTLS). 다른 값은 422 |
| `imap_host` | 993(SSL)으로 접속합니다. 보낸편지함에 사본을 넣는 데만 씁니다 |
| `sender_ids` | 발송 권한을 줄 멤버의 사용자 id 전체. 빼면 그대로, 빈 배열이면 모두 거둡니다. 멤버가 아니면 400 |

응답과 `GET /representative?workspace_id=1`은 비밀번호를 뺀 설정에 `workspace_id`, `senders`(`id`, `name`, `email`), `is_verified`, `last_verified_at`, `last_error`가 붙습니다. 등록 전에는 `null`입니다. `DELETE`는 204이고 비밀번호를 지우며 발송 이력은 남깁니다.

연결에 실패하면 400·502이고 `받는 서버(IMAP): …`, `보내는 서버(SMTP): …`로 어느 쪽인지 알려 줍니다. 이전 설정은 그대로입니다. 내부망을 가리키는 서버 주소는 400입니다.

도메인 메일의 서버 주소는 메일 서비스마다 다릅니다. 도메인 이름이 아니라 메일을 맡긴 회사의 안내를 따릅니다. 예를 들어 네이버웍스는 `smtp.worksmobile.com`(465 또는 587), `imap.worksmobile.com`(993)이고, 비밀번호는 로그인 비밀번호가 아니라 외부 앱 비밀번호입니다([네이버웍스 안내](https://help.worksmobile.com/ko/use-guides/mail/settings/pop3-imap-smtp/)). 다음 메일에 도메인을 연결해 쓰면 `provider`를 `daum`으로 고릅니다.

#### 첨부 네 가지

| 붙일 파일 | 방법 | 필요한 값 |
|-----------|------|-----------|
| 받은 메일의 첨부 | `attachments`에 `source: "mail"` | `uid`, `folder`(기본 `INBOX`), `part_id`. 메일 상세의 값 그대로 |
| 회사 문서함 파일 | `attachments`에 `source: "document"` | `workspace_id`, `file_id`. 볼 수 있는 문서만 |
| PC에서 고른 파일(앱 화면) | `POST /send/files`의 `files` | 파일 |
| 업로드 링크로 올린 PC 파일 | `attachments`에 `source: "upload"` | `upload_key`(그 링크로 올린 파일 모두) 또는 `upload_id`(한 파일). 본인이 올린 것만 |

받은 메일의 첨부는 서버가 메일함에서 직접 가져옵니다. 화면에서 내려받아 다시 올리지 않습니다.

전달 화면은 상세 응답의 `attachments` 중 `inline`이 false인 항목을 기본으로 골라 두고, 사용자가 뺀 것을 제외해 보냅니다. 제목의 `FW:`와 인용 본문은 화면이 `subject`와 `body`에 넣습니다.

#### 파일 올려 보내기

`POST /send/files`는 `multipart/form-data`입니다. `payload`는 `/send` 요청과 같은 JSON을 문자열로 넣고, `files`는 파일마다 한 번씩 넣습니다. 응답은 `/send`와 같습니다. 올린 파일은 서버에 저장하지 않습니다.

```ts
const form = new FormData();
form.append("payload", JSON.stringify({ to, subject, body, cc, bcc, attachments }));
files.forEach((file) => form.append("files", file));
await fetch("/api/v1/mail/send/files", { method: "POST", headers: { Authorization: `Bearer ${token}` }, body: form });
```

`Content-Type` 헤더는 직접 넣지 않습니다. 브라우저가 boundary와 함께 넣습니다. 올릴 파일이 없으면 `/send`를 씁니다.

#### PC 파일 업로드 링크

ChatGPT·Claude 같은 MCP 연결에서는 파일 바이트를 `/send/files`로 보낼 수 없어서, 메일 첨부용 임시 업로드 링크를 씁니다. 문서함에는 저장하지 않습니다. 앱 화면은 지금처럼 `/send/files`를 쓰면 됩니다.

1. `POST /api/v1/mail/upload-link` (JWT, 본문 없음) → 201

   ```json
   {
     "upload_key": "Qm3x8V2kT1aZ0pLs",
     "url": "https://api.koc-erp.co.kr/media/mail-upload/<token>",
     "direct_url": "https://api.koc-erp.co.kr/api/v1/mail-link/<token>/file",
     "expires_in": 1800,
     "keep_seconds": 86400,
     "max_count": 20,
     "max_total_bytes": 26214400
   }
   ```

2. 사용자가 `url`을 브라우저로 열어 PC 파일을 고르거나, Claude가 `curl --fail-with-body -F 'file=@<파일>' '<direct_url>'`로 파일마다 올립니다. 로그인 대신 링크 서명을 확인하고, 링크는 30분 동안 씁니다.
3. `GET /api/v1/mail/uploads?upload_key=...` (JWT)로 올라간 파일을 봅니다. 항목은 `id`, `upload_key`, `filename`, `content_type`, `size`, `created_at`, `expires_at`입니다.
4. `POST /send`의 `attachments`에 `{"source": "upload", "upload_key": "..."}`를 넣습니다. 한 파일만이면 `{"source": "upload", "upload_id": 12}`입니다.

- 한 링크로 20개, 합계 25MB까지 올립니다. 넘으면 업로드가 400입니다.
- 올린 파일은 24시간 동안 붙일 수 있고, 지나면 저장소와 기록에서 지웁니다. 같은 파일을 그 안에 여러 번 보낼 수 있습니다.
- 남의 파일이나 기한이 지난 파일은 404 `올린 파일을 찾을 수 없습니다. 올린 지 하루가 지났으면 다시 올려 주세요.`입니다.
- 업무 대화 초안(`send_mail`)의 `payload.attachments`에서는 `upload_key` 하나가 파일마다 한 줄(`upload_id`, `filename`, `size`)로 풀려 나옵니다.

#### 한도와 오류

모두 합쳐 최대 20개, 25MB입니다. 첨부를 하나라도 가져오지 못하면 메일을 보내지 않습니다.

| 상태 | 문구 | 경우 |
|------|------|------|
| 400 | `첨부는 20개까지 보낼 수 있습니다.` | 개수 초과 |
| 400 | `첨부는 모두 합쳐 25MB까지 보낼 수 있습니다.` | 용량 초과 |
| 400 | `메일 용량이 메일 서버의 한도를 넘었습니다. 첨부를 줄여 주세요.` | 25MB 이하여도 Daum·Naver가 거절 |
| 400 | `메일 첨부는 uid와 part_id가 필요합니다.` / `문서 첨부는 workspace_id와 file_id가 필요합니다.` / `PC 파일 첨부는 upload_key나 upload_id가 필요합니다.` | 값 누락 |
| 404 | `첨부를 찾을 수 없습니다.` / `메일을 찾을 수 없습니다.` / `문서를 찾을 수 없습니다.` / `올린 파일을 찾을 수 없습니다. …` | 없거나 볼 수 없는 파일 |
| 422 | 검증 오류 | 모르는 `source`, 잘못된 `payload` JSON |
| 502 | `문서 파일을 가져오지 못했습니다.` / `올린 파일을 가져오지 못했습니다.` / `메일 발송에 실패했습니다.` | 저장소·메일 서버 오류 |

전달된 메일(`.eml`)은 `application/octet-stream` 파일로 붙습니다. 문서함 파일을 붙이면 그 문서의 발송 이력(`GET /api/v1/document/{workspace_id}/file/{file_id}/mail`)에 성공·실패가 남습니다. 이력의 받는 사람은 `to`와 `cc`이고 `bcc`는 남기지 않습니다.

## 에이전트

고정 스킬 이름은 `mail`입니다. 도구는 `list_mails`, `get_mail`, `propose_send_mail`입니다. `get_mail`은 `body`와 첨부 메타만 모델에 넘기고 `html`·`text`는 넘기지 않습니다. 발송 초안 `kind`는 `send_mail`이고 `payload`는 `to`, `subject`, `body`, 선택 `cc`·`bcc`·`attachments`·`in_reply_to`·`send_as`·`sender`입니다. 대표 메일로 보내는 초안이면 `send_as`가 `representative`이고 `sender`가 보내는 대표 주소입니다. `attachments` 항목은 `/send`의 지정 값에 `filename`, `content_type`, `size`가 더 있습니다. 확정 응답에 `mails` 배열이 추가됩니다. 항목은 `action_id`, `sender`, `to`, `cc`, `bcc`, `subject`, `attachments`입니다. 대화에서는 받은 메일의 첨부와 문서함 파일만 붙일 수 있습니다. 계정이 없으면 도구가 400을 내고, 화면은 설정으로 안내하면 됩니다.

## MCP

공개되는 것:

- `GET /api/v1/mail/account`
- `GET /api/v1/mail/messages`
- `GET /api/v1/mail/search` (`mail_search`). MCP에서는 한 번에 20통까지입니다
- `GET /api/v1/mail/folders` (`mail_folders`)
- `GET /api/v1/mail/messages/{uid}`. MCP 호출에서는 `html`·`text`가 빈 문자열이고 `body`와 `attachments`만 채웁니다.
- `POST /api/v1/mail/messages/{uid}/attachments/{part_id}/link` (`mail_attachment_download`). 받은 첨부를 30분짜리 링크로 받습니다
- `POST /api/v1/mail/upload-link` (`mail_upload_link`), `GET /api/v1/mail/uploads` (`mail_uploads`). PC 파일을 문서함에 올리지 않고 메일에 붙입니다
- `POST /api/v1/mail/send` (즉시 발송). `attachments`로 받은 메일 첨부, 문서함 파일, 업로드 링크로 올린 PC 파일을 붙이고, `in_reply_to`로 답장을 원본에 잇습니다. `send_as`로 대표 메일을 고릅니다(`estimate_send`, `repair_send`도 같음)

열지 않는 것:

- `PUT /account`, `PUT /account/notify`, `DELETE /account` (앱 비밀번호와 수신 범위 변경)
- `/representative` (대표 메일 설정과 발송 권한)
- `GET /messages/{uid}/attachments/{part_id}`, `POST /send/files` (파일 바이트). 첨부 받기는 위의 링크를 씁니다
- `/api/v1/mail-link/...` (로그인 없이 링크 서명으로 여는 업로드 경로)
- `POST /messages/{uid}/reply-draft` (연결한 AI가 직접 씁니다)

## 구현 체크리스트

- 설정 화면에 `daum`과 `naver` 중 하나를 고르게 한다. 응답 `provider`로 현재 연결을 표시한다.
- 설정 화면에 비밀번호를 다시 보여 주지 않는다. `configured`와 `username_masked`만 쓴다.
- `PUT` 실패 문구를 그대로 보여 준다.
- 업무 대화에서 `send_mail` 초안이 `pending`일 때만 확정 버튼을 띄운다. 확정 전에는 보냈다고 표시하지 않는다. `payload.attachments`가 있으면 파일 이름과 크기를 확정 버튼 위에 보여 준다.
- 메일 쓰기·회신·전달 화면에 파일 선택과 문서함 파일 선택을 둔다. 합계 용량을 보여 주고 `attachment_limits.max_total_bytes`를 넘으면 보내기를 막는다.
- 메일·견적서·수리내역서 보내기 화면에서 `representatives`가 있으면 보내는 사람을 고르게 한다(본인 주소가 기본). 비어 있으면 고르는 칸을 숨긴다. 보내기 전에 실제 보내는 주소를 보여 준다.
- 소유자·관리자 설정 화면에 대표 메일 등록과 발송 권한 직원 고르기를 둔다. 비밀번호는 다시 보여 주지 않는다.
- 업무 대화 초안의 `payload.sender`가 있으면 확정 버튼 위에 보내는 주소로 보여 준다.
- 발송 중에는 보내기 버튼을 잠근다. 첨부가 크면 수십 초 걸릴 수 있고, 다시 누르면 두 번 나간다.
- MCP/외부 에이전트용으로 계정 등록 UI는 앱 설정에만 둔다.
- 로그인 후 `ws/notification/{user_id}/`를 연다. `new_notification`의 `notification.metadata.kind`가 `mail`이면 토스트를 띄우고, `importance`를 뱃지로 보여주고 `uid`로 메일 상세를 연다.
- 소켓이 끊기면 다시 연결하고, 그 사이 알림은 목록 API로 맞춘다.
- 수신 범위는 `notify_importances`로 그리고, 저장은 `PUT /account/notify`만 쓴다.

## 비범위

- 개인 계정의 Gmail 등 Daum·Naver 외 제공자. 도메인 메일은 대표 메일로만 등록합니다
- 한 사람이 개인 메일 계정을 여러 개 등록하기
- 대표 메일의 받은편지함 읽기, 앱 화면의 대표 메일 발송 이력
- 25MB를 넘는 대용량 첨부(링크 발송)
- 올린 첨부의 임시 저장
- 폴더 생성·이동 UI
- MCP로 자격증명 저장
- 워크봇 예약 발송
- 받은편지함 외 폴더의 도착 알림
- 메일 서버의 즉시 푸시. 확인 주기는 약 60초입니다.
