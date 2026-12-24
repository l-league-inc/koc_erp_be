# 워크스페이스

KOC 워크스페이스의 데이터 원본은 Django입니다. Notion.com과 동기화하지 않습니다. 저장 모양만 Notion 데이터베이스(속성, 레코드, 블록, 보기)를 따릅니다.

## 모델

| 모델 | 역할 |
|------|------|
| `Workspace` | 회사 공간. 슬러그 `koc`가 기본 시드 |
| `WorkspaceMember` | `owner` / `admin` / `member`. 이름 조회는 `GET /{workspace_id}/member`, 등록·관리는 [workspace_members_frontend.md](workspace_members_frontend.md) |
| `Database` | 업무 데이터베이스. `section`은 페이지 이름, `section_slug`는 페이지 키. `access`는 본문 수정 권한 `member` 또는 `admin`. `seed_koc_workspace` 슬러그는 `hr`, `daily`, `gov`, `purchase`, `sales`, `docs` |
| `Page` | 사이드바 노드. `folder`, `document`, `database`, `linked_view`. 데이터베이스 페이지는 직계 폴더의 이름과 키를 `section`에 맞춥니다. 문서의 `access`는 그 페이지 블록 수정 권한 |
| `PageFavorite` | 사용자별 페이지 즐겨찾기 |
| `Property` | 컬럼. 데이터베이스마다 `title` 타입은 하나 |
| `Record` | 행이자 페이지. `title`은 제목 속성과 같이 저장되고 `icon`은 페이지 아이콘 |
| `PropertyValue` | 타입별 값. `(record, property)`는 삭제되지 않은 행만 유니크 |
| `RelationLink` | relation 속성 연결 |
| `Block` | 페이지 본문. 기본 블록과 `toggle`, `callout`, `code`, `image`, `simple_table`, `simple_columns`, `math_equation`, `link_preview`. `plain_text`는 검색에 쓰는 보이는 글 |
| `View` | 표/보드/목록/캘린더/갤러리와 필터. 보드·캘린더·갤러리는 `config`로 기준 속성을 검사 |
| `RecordActivity` | 생성·수정 스냅샷. `source`는 `user`, `mcp`, `agent`. 조회는 `GET /record/{id}/activity`. 블록 트리는 넣지 않습니다 |
| `DocumentRevision` | 레코드 또는 문서 페이지를 고치기 직전 본문. 최근 50건. 조회와 복원은 `GET|POST /record/{id}/revision`, `/page/{id}/revision` |
| `RecordComment` | 레코드 하단 댓글. 답글은 한 단계 |
| `BlockComment` | 블록 댓글. 답글은 한 단계. 루트만 `resolved_at`으로 해결 표시 |
| `CollabEvent` | 문서방 블록 변경. `collab_seq`와 함께 최근 100건. `since`로 빠진 변경만 전달 |
| `DatabaseTemplate` | 새 레코드에 복사할 제목, 값, 블록 |

롤업, 버튼, Notion 동기화, 글자 단위 병합은 없습니다. 수식과 북마크, 본문 표, 다단은 블록으로 저장합니다. 같은 문서를 연 멤버에게는 블록 변경과 커서를 알립니다.

저장은 REST이거나 문서방 소켓의 `op`입니다. 멤버 화면에는 `ws/workspace/{workspace_id}/`로 변경 사실만 알립니다. 열린 문서의 블록과 커서는 `ws/workspace/{workspace_id}/collab/{record|page}/{id}/`입니다. 프론트 계약은 [workspace_realtime_frontend.md](workspace_realtime_frontend.md), [workspace_collab_frontend.md](workspace_collab_frontend.md)입니다.

## 조회

- `q`는 제목, 속성 텍스트, 블록의 보이는 글을 봅니다. 서식 키와 파일 경로는 보지 않습니다.
- 필터 목록은 AND입니다. `{op: "and"|"or", filters: [...]}` 그룹은 한 단계 더 중첩할 수 있습니다.
- `created_at`, `updated_at`, `created_by`, `last_edited_by`는 속성 행 없이 필터와 정렬에 쓸 수 있습니다.
- 관계 값을 읽을 때는 `{id, title, database_id, database_slug}`이고, 쓸 때는 레코드 id 배열입니다.
- `config.two_way`가 참이면 반대 속성을 만들고 링크를 같이 갱신합니다. 기존 관계는 한 방향입니다.
- 통합대장은 데이터베이스가 아니라 워크스페이스 전체 레코드 조회입니다. `database_slug` 없이 `POST /api/v1/workspace/query`를 호출합니다.

## 삭제

- 레코드 삭제는 `deleted_at`만 찍습니다. 값, 블록, 관계는 남습니다.
- 데이터베이스 삭제는 속한 레코드까지 소프트 삭제하므로 휴지통 목록에 나오지 않습니다.

## 시드

두 명령 모두 워크스페이스 `koc`가 없으면 만들고, 활성(`status=A`) 사용자를 멤버로 넣습니다. 이미 있는 데이터베이스와 속성은 덮어쓰지 않습니다. 같은 제목의 레코드도 다시 만들지 않습니다.

- `python manage.py seed_koc_workspace`: 단순 여섯 영역. `section`은 비어 있습니다. 담당은 `people`이고 사용자 id입니다. 고정 스킬 중 일정만 `daily`를 씁니다. 나머지 다섯 영역(`hr`, `gov`, `purchase`, `sales`, `docs`)은 화면에서 숨기고 AI에게도 숨깁니다(아래 "AI 숨김 영역").
- `python manage.py seed_koc_pages`: CSV 원본은 `app/workspace/fixtures/koc/`입니다. 데이터베이스 15개를 `section`으로 여섯 페이지에 묶고, 값이 있는 행을 레코드로 넣습니다. 프론트 속성 표는 [koc_pages_frontend.md](koc_pages_frontend.md)입니다.

`seed_koc_pages`의 페이지 키는 `hr`, `daily`, `gov`, `purchase`, `sales`, `docs`입니다. 글자는 `seed_koc_workspace` 데이터베이스 slug와 같고, 데이터는 다릅니다. 그 `hr`의 담당은 멤버 id이고, CSV `attendance.employee`는 임직원 레코드 관계입니다. 고정 스킬은 일정을 빼고 CSV 데이터베이스를 씁니다. 출근은 `attendance`, 휴가는 `leave`, 일정은 시드 `daily`, 견적 레코드는 `quotes`, 출장은 `trip`, A/S는 `after_service`입니다. 견적서 파일은 `estimate` 스킬이고 레코드를 만들지 않습니다.

### AI 숨김 영역

`workspace.utils.AI_HIDDEN_DATABASE_SLUGS`(`hr`, `gov`, `purchase`, `sales`, `docs`)는 화면에서 숨긴 시드 영역입니다. AI 경로에서는 없는 영역처럼 다룹니다.

- 에이전트: `list_databases`에서 빠지고, `get_database_schema`·`query_records`·`propose_*`로 지정하면 404입니다. slug 없는 `query_records`에도 그 행이 없습니다. 이미 만들어진 초안의 확정은 막지 않습니다.
- 워크봇: 초안 설계 프롬프트 목록과 `list_databases`에서 빠집니다. 사람이 봇 대상(`database_slug`)으로 고른 영역은 그 봇에서만 엽니다.
- MCP(`X-KOC-Client: mcp`): `database_list`, `record_query`, `workspace_search`에서 빠지고 `database_get`, `record_create`는 404입니다.
- 프론트가 쓰는 REST 응답(헤더 없음)은 그대로입니다.

관계 대상은 세 데이터베이스입니다.

| 대상 slug | 가리키는 칸 |
|-----------|-------------|
| `employees` | 근무·휴가·출장의 임직원, 일일 업무·정부과제·재고·문서의 담당, 휴가 승인자, 출장 신청자, A/S 처리담당, 사내규정 승인자 |
| `clients` | 일일 업무, 과제 지출, 견적, A/S, 회사 문서의 거래처 |
| `projects` | 일일 업무, 과제 지출, 회사 문서의 정부과제 |

값 규칙:

- 금액은 통화 기호를 뺀 숫자입니다.
- 한국어 날짜는 ISO 날짜로 저장합니다.
- `출장기간`처럼 화살표가 있는 값은 `{start, end}`입니다.
- 근무기록명이 비어 있으면 `근무일` 뒤에 `출근`을 붙인 제목을 씁니다.
- 칸이 모두 빈 행은 넣지 않습니다.
- 연결 대상을 찾지 못하면 그 관계만 비우고 경고를 출력합니다.

구매 / 발주 / 재고 페이지의 데이터베이스는 `inventory`입니다. 최근 발주는 텍스트 속성 `latest_order`입니다.

## 권한

- 직원별 숨긴 페이지는 `WorkspaceMember.hidden_pages`에 있고 `workspace/page_access.py`가 막습니다. `get_database`·`get_record`·`get_page`·`accessible_databases` 같은 공통 함수가 기본으로 확인하므로, 새 조회 코드는 이 함수를 씁니다. `Record.objects`를 직접 읽는 목록은 `hidden_for`로 따로 빼야 합니다. 본인 범위를 스스로 확인하는 전용 기능만 `unrestricted()`를 씁니다. 계약은 [workspace_page_access_frontend.md](workspace_page_access_frontend.md)입니다.
- 멤버가 아닌 워크스페이스 데이터는 403입니다. 없는 id는 404입니다.
- 워크스페이스 수정은 `owner`와 `admin`, 삭제는 `owner`만 가능합니다.
- 데이터베이스, 속성, 레코드, 블록, 보기, 템플릿, 댓글 작성, 휴지통 조회와 복원은 기본적으로 멤버라면 가능합니다.
- `Database.access` 또는 문서 `Page.access`가 `admin`이면 그 본문과 레코드 저장은 `owner`, `admin`만 가능합니다. 멤버는 조회, 댓글, 멘션이 되고 저장과 문서방 `op`는 403입니다. 속성·보기 수정은 그대로 멤버가 합니다. `access` 변경은 `owner`, `admin`만 가능합니다.
- 댓글 삭제는 작성자이거나 `owner`, `admin`만 가능합니다.
- 임직원 명부(`employees`)는 다른 사람 행을 바꿀 수 없습니다.
  - `owner`·`admin`(또는 시스템 관리자)이 앱 화면에서 저장할 때만 모든 값을 고칩니다. 대상은 행 추가, 삭제, 복제, 이름·사내 이메일·사번·직급·재직상태와 본문입니다.
  - 멤버는 본인 행의 연락처(`phone`)·위치(`location`)와 본문만 고칩니다. MCP·에이전트를 거친 관리자도 같습니다.
  - 그대로 다시 보낸 값은 바뀐 것으로 보지 않습니다.
- 본인 임직원 행은 로그인 이메일과 같은 사내 이메일로 찾습니다. 없으면 계정 이름과 같은 제목으로 찾되, 아래 두 경우에는 이름으로 잡지 않습니다(`employee/identity.py`).
  - 다른 계정 이메일이 적힌 행은 이름이 같아도 잡지 않습니다.
  - 같은 워크스페이스에 같은 이름의 다른 멤버가 있으면 "여러 건"으로 거절합니다.
- 근무 기록 복제와 개정 복원도 출퇴근 시각 guard를 거칩니다. 관리자 전용 문서는 멤버가 복제할 수 없고, 복제본도 `access`를 그대로 가집니다.
- `GET /api/v1/workspace/{workspace_id}/member`는 멤버의 `user_id`, `name`, `role`을 돌려줍니다. 담당 속성에 넣을 값은 `user_id`입니다.
- 제목 속성은 지우거나 타입을 바꿀 수 없습니다.

## API

라우터는 `api/v1/workspace`이고 인증은 JWT입니다. 레코드 값은 속성 slug가 키입니다.

조회 본문 예:

```json
{
  "database_slug": "sales",
  "filters": [{"property": "status", "op": "eq", "value": "접수"}],
  "sorts": [{"property": "due_date", "direction": "asc"}],
  "q": "A/S",
  "page": 1,
  "page_size": 20
}
```

연산은 `eq`, `neq`, `contains`, `in`, `gt`, `gte`, `lt`, `lte`, `is_empty`입니다. 사람 속성의 `"me"`는 호출자 id로 바뀝니다. `view_id`를 주면 그 보기의 필터를 먼저 적용하고, 요청에 정렬이 있으면 보기 정렬 대신 요청 정렬을 씁니다.

페이지 아이콘, 서식 블록, 댓글, 활동, 템플릿, 휴지통, 보드·캘린더·갤러리 설정은 [workspace_page_frontend.md](workspace_page_frontend.md)와 같습니다.

## MCP

ChatGPT 커넥터, Claude Code 플러그인([claude_code_plugin.md](claude_code_plugin.md)), Hermes는 같은 MCP(`/mcp`)를 씁니다.
공개 도구는 `app/mcp_server/catalog.py`의 `TOOLS` 레지스트리 하나로 정합니다. summary 문구로 추측하지 않습니다.
도구를 늘리거나 줄이면 `mcp_server/tests/test_catalog.py`의 `EXPECTED_TOOLS`와 아래 표를 함께 고칩니다.

### 권한 원칙

- 모든 도구는 연결한 사용자 토큰으로 기존 REST API를 부릅니다. 역할 확인은 API와 저장 guard가 매번 다시 합니다.
- MCP 실행기는 `X-KOC-Client: mcp`를 붙이고, 활동 로그 `source`는 `mcp`입니다.
- `record_create`·`record_update` 같은 일반 저장은 관리자여도 **멤버 규칙**입니다.
  - 근태·휴가·출장·지출·구매는 본인 것만 저장되고, 상태는 대기로 저장됩니다.
  - 승인상태와 승인자는 바꿀 수 없습니다.
  - 임직원 명부(`employees`)는 본인 행의 연락처(`phone`)와 위치(`location`)만 고칩니다.
- 관리자 결정은 `approval_decide` 하나로만 합니다. 대상은 휴가·야근·출장·지출·구매의 승인·반려입니다.
  - 서비스가 관리자 역할과 대기 상태를 먼저 확인합니다.
  - 그다음 `update_record(..., manager_decision=True)`로 저장합니다. 이 플래그는 전용 결정 서비스만 넘깁니다.
- 퇴사·복직, 멤버 등록과 역할 변경, 연차 부여와 기준 변경, 모든 삭제는 MCP로 열지 않습니다.
- `me` 응답은 `email`, `name`, `nickname`, `is_employee`, `unread_notification_count`만 돌려줍니다.

### 도구

kind: read 조회, write 본인 범위 추가·수정, decide 관리자 결정(destructive 표시), send 외부 메일(open_world·destructive 표시)

| 도구 | API | kind | 비고 |
|------|-----|------|------|
| `me` | `GET /api/v1/auth/me` | read | 표시용 필드만 |
| `notice_list`, `notice_get` | `GET /api/v1/notice`, `/{notice_id}` | read | 상세는 조회수 +1 |
| `notification_list`, `notification_unread_count` | `GET /api/v1/notification`, `/unread-count` | read | |
| `workspace_list`, `workspace_get`, `member_list` | `GET /workspace`, `/{workspace_id}`, `/{workspace_id}/member` | read | |
| `database_list`, `database_get`, `template_list` | `GET /workspace/database`, `/{database_id}`, `/{database_id}/template` | read | |
| `record_query`, `record_get`, `workspace_search` | `POST /workspace/query`, `GET /record/{record_id}`, `POST /workspace/search` | read | |
| `record_create`, `record_update` | `POST /database/{database_id}/record`, `PATCH /record/{record_id}` | write | 멤버 규칙 |
| `record_comment_list`, `record_comment_create`, `record_activity` | `/record/{record_id}/comment`, `/activity` | read·write | 댓글 삭제 없음 |
| `page_list`, `page_get`, `page_block_list` | `GET /{workspace_id}/page`, `/page/{page_id}`, `/page/{page_id}/block` | read | |
| `page_create`, `page_block_create` | `POST /{workspace_id}/page`, `/page/{page_id}/block` | write | 기존 블록은 바꾸지 않음 |
| `dashboard_summary`, `dashboard_activity`, `dashboard_leave` | `GET /api/v1/dashboard/...` | read | `/dashboard/mail` 제외 |
| `attendance_today`, `attendance_clock_in`, `attendance_clock_out`, `trip_return`, `overtime_request` | `/api/v1/attendance/...` | read·write | 본인, 시각은 서버. `trip_return`은 퇴근 없이 출장 복귀시각만 |
| `leave_balance`, `leave_balances`, `leave_preview`, `leave_policy`, `leave_grants` | `GET /api/v1/leave/...` | read | `leave_balances`는 관리자 |
| `leave_request` | `POST /api/v1/leave/request` | write | 본인, 대기 |
| `trip_request`, `expense_request`, `purchase_request` | `POST /api/v1/approval/trip`, `/expense`, `/purchase` | write | 본인, 대기 |
| `trip_cancel` | `POST /api/v1/approval/trip/{record_id}/cancel` | write | 본인 출장. 대기면 바로 취소, 승인이면 관리자 승인을 받는 취소 요청. 관리자는 바로 취소 |
| `trip_cancel_status` | `GET /api/v1/approval/trip/{record_id}/cancel` | read | 승인상태·취소 요청 결과(대기·승인·반려와 반려 사유) |
| `approval_pending` | `GET /api/v1/approval/pending` | read | 관리자 전체, 멤버 본인 |
| `approval_decide` | `POST /api/v1/approval/decide` | decide | 관리자·소유자 |
| `workbot_list`, `workbot_stats`, `workbot_runs` | `GET /api/v1/workbot...` | read | |
| `workbot_create`, `workbot_update`, `workbot_run`, `workbot_run_confirm` | `/api/v1/workbot...` | write | 수정·실행·확정은 만든 사람이나 관리자 |
| `document_spaces`, `document_folders`, `document_files`, `document_search`, `document_get`, `document_mail_history`, `document_download` | `/api/v1/document/{workspace_id}/...` | read | 개인 문서함은 본인만 |
| `document_upload_attachment`, `document_save_text`, `document_upload_link`, `document_upload`, `document_register` | `POST /api/v1/document/{workspace_id}/attachment`, `/text`, `/upload-link`, `/upload`, `/file` | write | 미디어 올리기. `attachment`는 ChatGPT 전용(첨부·만든 파일), Claude가 만든 파일은 `/upload-link`의 `direct_url`. 덮어쓰기 없음 |
| `mail_accounts`, `mail_list`, `mail_search`, `mail_folders`, `mail_get` | `GET /api/v1/mail/...` | read | 본인 계정. `mail_search`는 보낸 사람·제목·기간 |
| `mail_attachment_download` | `POST /api/v1/mail/messages/{uid}/attachments/{part_id}/link` | read | 받은 첨부를 로그인 없이 받는 30분짜리 링크. 저장소에 복사하지 않음 |
| `mail_upload_link` | `POST /api/v1/mail/upload-link` | write | PC 파일을 메일 첨부용으로 잠시 올리는 링크. 문서함에 저장하지 않고 24시간 뒤 지움 |
| `mail_uploads` | `GET /api/v1/mail/uploads` | read | 그 링크로 올린 파일 |
| `mail_send` | `POST /api/v1/mail/send` | send | 확인 후 한 번. 받은 메일 첨부·문서함 파일·올린 PC 파일을 붙이고 답장을 원본에 이을 수 있음. `send_as=representative`는 회사 대표 메일(관리자와 권한을 받은 직원만, `estimate_send`·`repair_send`도 같음) |
| `estimate_draft`, `estimate_from_instruction`, `estimate_pdf` | `POST /api/v1/estimate/documents/.../json` | write | 레코드 저장 없음 |
| `estimate_send` | `POST /api/v1/estimate/documents/send` | send | 확인 후 한 번 |
| `repair_draft`, `repair_from_instruction` | `POST /api/v1/repair/documents/.../json` | write | 저장과 재고 변경 없음 |
| `repair_issue` | `POST /api/v1/repair/statements` | write | 교체 부품 재고 차감. 확인 후 한 번. 취소는 앱에서만 |
| `repair_list`, `repair_pdf` | `GET /api/v1/repair/statements`, `.../{statement_id}/pdf/json` | read | |
| `repair_send` | `POST /api/v1/repair/statements/{statement_id}/send` | send | 확인 후 한 번 |
| `web_search` | `POST /api/v1/search` | read | 공개 웹 조회 |

### 열지 않는 것

- 모든 DELETE, 블록 통째 저장(PUT), 블록·속성·보기·템플릿 수정, 페이지 이동·복원·복제, 휴지통 복원
- 멤버 등록·역할 변경·관리 목록, 퇴사·복직, 연차 부여·취소·기준 변경, 휴가·야근 개별 결정 API(`approval_decide`로 통합)
- 앱 대화(`/api/v1/agent`), 워크봇 초안(LLM), 대시보드 메일 요약(LLM·타인 메일)
- 알림 읽음 처리(GET 쓰기), 메일 계정 등록·삭제, 대표 메일 설정, 문서 내용 교체·본문 이미지 업로드 URL, `/api/v1/auth` 쓰기

## Hermes

Hermes Agent의 언어 모델은 ChatGPT(OpenAI) API 키를 사용합니다. 이 저장소는 Hermes 프로세스를 띄우지 않습니다.

Hermes나 ChatGPT 커넥터는 기존 MCP(`/mcp`) OAuth로 붙습니다. 도구 연결은 이 서버의 MCP입니다. Notion API 키는 쓰지 않습니다. 데이터는 Django 워크스페이스에 있고, Hermes도 위 MCP 도구와 권한 원칙을 그대로 따릅니다.

앱 화면의 대화는 `/api/v1/agent`가 같은 모델을 호출합니다. 프롬프트에는 스킬 이름과 설명만 넣고, 필요한 스킬 전문을 읽은 뒤 처리합니다. 생성·수정은 사용자가 확정한 뒤에 저장합니다.

## 워크봇 예약 실행기

서버 프로세스(`config/asgi.py`)가 뜨면 `assistant.scheduler`의 백그라운드 스레드가 30초마다 `run_due_workbots`를 부릅니다. railway 설정에서는 기본으로 켜지고 `WORKBOT_SCHEDULER=0`이면 끕니다. 주기는 `WORKBOT_SCHEDULER_INTERVAL`(초)입니다. 워커가 여러 개여도 `claim_due_workbots`가 `next_run_at`을 조건부 UPDATE로 먼저 다음 일정으로 넘기므로 중복 실행되지 않습니다. 서버 안 스케줄러를 끈 환경에서는 `python manage.py run_workbot_scheduler`를 별도 프로세스로 두거나 `python manage.py run_due_workbots`를 주기적으로 부릅니다.
