---
title: 워크스페이스 API
audience: frontend
---

# 워크스페이스 API

KOC 워크스페이스의 업무 데이터는 `api/v1/workspace`에 있습니다. 화면의 데이터베이스는 slug로 구분합니다. 옛 사이드바는 `section_slug`로 묶고, 새 사이드바는 `GET /{workspace_id}/page`의 `parent_id`로 트리를 만듭니다. 인증은 기존 JWT입니다. 기본 페이지의 속성 표는 [koc_pages_frontend.md](koc_pages_frontend.md)입니다. 레코드 본문, 댓글, 활동, 보드·캘린더·갤러리, 템플릿, 휴지통, 페이지 트리는 [workspace_page_frontend.md](workspace_page_frontend.md)입니다. WebSocket 변경 알림은 [workspace_realtime_frontend.md](workspace_realtime_frontend.md)입니다.

## 유저 플로우

1. 로그인 후 `GET /api/v1/workspace`로 속한 공간을 가져옵니다. 시드 공간의 slug는 `koc`입니다.
2. `GET /api/v1/workspace/database`로 사이드바를 그립니다. 응답은 `position`, `id` 오름차순입니다. `section_slug`가 같은 항목을 한 페이지로 모으고, 페이지 순서는 그 그룹의 가장 작은 `position`입니다. 속성 표는 [koc_pages_frontend.md](koc_pages_frontend.md)입니다.
3. 영역을 열면 `GET /api/v1/workspace/database/{database_id}`의 `properties`와 `views`로 표 머리와 탭을 만듭니다.
4. 탭의 `filters`와 `sorts`를 `POST /api/v1/workspace/query`에 넣거나, `view_id`만 넣습니다. `내 담당` 보기는 `owner = me`라서 서버가 로그인 사용자로 바꿉니다.
5. 행을 누르면 `GET /api/v1/workspace/record/{record_id}`로 값과 블록을 엽니다.
6. 저장은 `POST .../record` 또는 `PATCH /api/v1/workspace/record/{record_id}`입니다. 수정 요청에 없는 키는 유지됩니다. `blocks`를 보내면 본문 전체를 바꿉니다.
7. 통합대장은 데이터베이스를 비운 `POST /api/v1/workspace/query`입니다. 각 행의 `database_slug`로 영역을 구분합니다.

## 영역

아래 여섯 개는 `python manage.py seed_koc_workspace`가 만듭니다. `section`은 빈 문자열입니다. 고정 스킬은 일정만 이 중 `daily`를 쓰고, 나머지는 CSV 페이지 데이터베이스를 씁니다. 출근은 `attendance`, 휴가는 `leave`, 일정은 `daily`, 견적은 `quotes`, 출장은 `trip`, A/S는 `after_service`입니다. CSV 기본 페이지는 [koc_pages_frontend.md](koc_pages_frontend.md)입니다. `hr`, `gov`, `purchase`, `sales`, `docs`는 화면에서 숨기고, 에이전트·워크봇·MCP에도 보이지 않습니다. REST `GET /database` 응답에는 그대로 있습니다.

| slug | 화면 | 주요 속성 |
|------|------|-----------|
| `hr` | 인사 / 근태관리 | `status`, `kind`(출근/휴가/출장), `due_date`, `owner`, `memo` |
| `daily` | 일일 업무 관리 | `status`, `owner`, `due_date`, `memo` |
| `gov` | 정부과제 및 거래처 | `status`, `kind`(과제/거래처), `owner`, `due_date`, `memo` |
| `purchase` | 구매 / 발주 / 재고 | `quantity`, `safety_stock`, `status`, `owner`, `due_date` |
| `sales` | 영업 / 견적 / A/S | `kind`(견적/A/S), `status`, `owner`, `due_date`, `amount` |
| `docs` | 문서 및 사내규정 | `status`, `category`, `owner`, `due_date`, 블록 본문 |

`title`은 모든 데이터베이스의 제목 속성입니다. 응답 `title`과 `values.title`은 같습니다. 상태 이름은 `진행 중`, `완료`, `대기`, `접수`처럼 옵션 `name`입니다. 이 여섯 영역의 담당 `owner`는 사용자 id 배열입니다. CSV 페이지의 임직원 칸은 레코드 관계입니다.

## 공통

없는 id는 404, 멤버가 아니면 403, 값이 스키마와 다르면 400입니다. 삭제는 소프트 삭제이고 응답은 204입니다. 워크스페이스 수정은 `owner`와 `admin`, 삭제는 `owner`만 가능합니다. 데이터베이스, 속성, 레코드, 블록, 보기는 멤버라면 읽고 쓸 수 있습니다. 제목 속성은 지우거나 타입을 바꿀 수 없습니다. 값이 있는 속성은 타입을 바꿀 수 없습니다.

슬러그는 영문 소문자로 시작하고 숫자와 `_`만 씁니다.

## 워크스페이스

`GET /` 목록. 항목은 `id`, `name`, `slug`, 아래 기본정보 9칸, `role`(`owner`/`admin`/`member`), `created_at`, `updated_at`.

`POST /` 생성. 201. 호출자가 소유자가 됩니다.

```json
{"name": "KOC", "slug": "koc"}
```

`GET /{workspace_id}` 상세. 목록 항목과 같은 필드입니다. 멤버라면 누구나 볼 수 있습니다.

`PATCH /{workspace_id}` 이름, 슬러그, 기본정보. `owner`와 `admin`만 쓸 수 있고 `member`는 403입니다. 보낸 키만 바꿉니다. 응답은 상세와 같습니다.

### 기본정보

세금계산서에 적는 회사 정보입니다. 전화번호와 비고는 세금계산서에 없는 추가 칸입니다. 처음에는 모두 빈 문자열입니다.

| 키 | 화면 | 규칙 |
|----|------|------|
| `business_number` | 사업자등록번호 | 숫자 10자리. 하이픈은 있어도 없어도 되고 저장은 `000-00-00000`. 국세청 검증번호가 맞지 않으면 400 |
| `representative_name` | 대표자명 | 50자 이하 |
| `address` | 주소 | 255자 이하 |
| `business_type` | 업태 | 100자 이하 |
| `business_item` | 종목 | 100자 이하 |
| `representative_email` | 대표 이메일 | 이메일 형식 |
| `manager_email` | 담당자 이메일 | 이메일 형식 |
| `phone` | 전화번호 | 숫자, `-`, `+`, 괄호, 공백. 숫자 8~15자리. 20자 이하 |
| `memo` | 비고 | 제한 없음 |

앞뒤 공백은 지우고 저장합니다. 빈 문자열이나 `null`을 보내면 그 칸을 비웁니다. 형식이 틀리면 400이고 `detail`에 칸 이름이 들어간 안내 문구가 옵니다. 길이 제한을 넘으면 스키마 단계에서 422가 날 수 있습니다. 한 칸이라도 틀리면 아무것도 저장하지 않습니다.

```json
{
  "business_number": "1234567891",
  "representative_name": "홍길동",
  "address": "서울특별시 강남구 테헤란로 1",
  "business_type": "제조업",
  "business_item": "산업용 기계",
  "representative_email": "ceo@example.com",
  "manager_email": "tax@example.com",
  "phone": "02-1234-5678",
  "memo": "세금계산서는 담당자 이메일로 받습니다."
}
```

응답의 `business_number`는 `"123-45-67891"`입니다.

`DELETE /{workspace_id}` 소유자만.

`GET /{workspace_id}/member` 멤버. `user_id`, `name`, `role`. 담당자 선택 목록은 이 `user_id`만 보냅니다.

## 데이터베이스

`GET /database` 목록. `id`, `workspace_id`, `name`, `slug`, `description`, `icon`, `section`, `section_slug`, `position`, `created_at`, `updated_at`. `section`은 페이지 이름이고 `section_slug`는 페이지 키입니다. 묶음이 없는 데이터베이스는 둘 다 빈 문자열입니다. 같은 `section_slug`를 한 사이드바 그룹으로 그립니다.

`POST /database` 생성. 201. 제목 속성을 함께 만듭니다. 상세 응답에 `properties`, `views`가 있습니다.

```json
{
  "workspace_id": 1,
  "name": "영업",
  "slug": "sales",
  "description": "",
  "icon": "briefcase",
  "section": "영업 / 견적 / A/S",
  "section_slug": "sales",
  "position": 0
}
```

`GET /database/{database_id}` 스키마. 목록 필드에 `properties`, `views`가 더 있습니다.

`PATCH /database/{database_id}` `name`, `slug`, `description`, `icon`, `section`, `section_slug`, `position`.

`DELETE /database/{database_id}` 데이터베이스와 속한 레코드를 지웁니다. 이 삭제는 휴지통 목록에 나오지 않습니다.

## 속성

`GET /database/{database_id}/property` 목록.

`POST /database/{database_id}/property` 생성. 201.

```json
{
  "name": "상태",
  "slug": "status",
  "type": "status",
  "position": 1,
  "config": {
    "options": [{"id": "waiting", "name": "대기", "color": "gray"}]
  }
}
```

속성 응답은 `id`, `database_id`, `name`, `slug`, `type`, `config`, `position`, `created_at`, `updated_at`입니다.

`PATCH /property/{property_id}` `name`, `slug`, `type`, `config`, `position`.

`DELETE /property/{property_id}` 제목 속성은 400입니다.

타입은 `title`, `text`, `number`, `select`, `multi_select`, `status`, `date`, `checkbox`, `url`, `email`, `phone`, `people`, `files`, `relation`입니다. `select`, `multi_select`, `status`는 생성할 때 `config.options`가 필수이고 항목은 `{id, name, color}`입니다. 항목을 이름 문자열(`["대기", "진행"]`)로 보내거나 `id`를 빼고 `{name}`만 보내도 서버가 `id`(이름의 영문·숫자, 없으면 `option`, `option_2`…)와 `color`(`gray`)를 채워 저장합니다. 응답은 항상 `{id, name, color}`입니다. 값이 없는 속성의 `type`만 바꿀 때(`PATCH`에 `config` 없음)는 옵션이 비어 있는 상태로 바뀌고, 이전 옵션이 있으면 유지됩니다. `relation`으로 바꿀 때는 `config.database_id`가 여전히 필요합니다. `relation`의 `config`는 `{database_id}`이고 같은 워크스페이스의 데이터베이스 id입니다.

## 값 모양

쓰기는 `values`의 키가 속성 slug입니다.

| 타입 | 쓰기 | 읽기 |
|------|------|------|
| `title`, `text`, `url`, `email`, `phone` | 문자열 | 문자열 |
| `select`, `status` | 옵션 `id` 또는 `name` | 옵션 `name` |
| `number` | 숫자 또는 숫자 문자열 | 문자열 |
| `date` | `YYYY-MM-DD` 또는 `{start, end}` | 하루는 ISO 문자열, 기간은 `{start, end}` |
| `checkbox` | boolean | boolean |
| `multi_select` | 옵션 이름 또는 id 배열 | 옵션 `name` 배열 |
| `people` | 사용자 id 배열 | 사용자 id 배열 |
| `files` | `{name, url}` 배열 | 같은 모양 |
| `relation` | 레코드 id 배열 | `{id, title, database_id, database_slug}` 배열 |

관계로 지운 레코드는 읽기 목록에서 빠집니다. 사람 이름은 `GET /{workspace_id}/member`로 붙입니다. URL은 `http://` 또는 `https://`로 시작해야 합니다. 빈 값(`null`, `""`, `[]`)을 보내면 그 속성을 지웁니다. 제목은 비울 수 없습니다.

## 보기

`GET /database/{database_id}/view` 목록.

`POST /database/{database_id}/view` 생성. 201.

```json
{
  "name": "진행중",
  "type": "table",
  "filters": [{"property": "status", "op": "eq", "value": "진행 중"}],
  "sorts": [{"property": "due_date", "direction": "asc"}],
  "config": {},
  "position": 1
}
```

응답은 `id`, `database_id`, `name`, `type`, `filters`, `sorts`, `config`, `position`, `created_at`, `updated_at`입니다. `type`은 `table`, `board`, `list`, `calendar`, `gallery`입니다. 보드·캘린더·갤러리의 `config`는 [workspace_page_frontend.md](workspace_page_frontend.md)에 있습니다.

`PATCH /view/{view_id}` 보낸 키만 바꿉니다. `DELETE /view/{view_id}`.

`seed_koc_workspace` 보기는 `table`이고 이름은 `전체`, `진행중`, `내 담당`, `완료`입니다. `seed_koc_pages` 보기는 `전체` 표 하나입니다.

## 조회

`POST /query`

```json
{
  "database_slug": "sales",
  "database_id": null,
  "view_id": null,
  "q": "",
  "filters": [{"property": "status", "op": "eq", "value": "접수"}],
  "sorts": [{"property": "due_date", "direction": "asc"}],
  "page": 1,
  "page_size": 20
}
```

`database_slug`, `database_id`, `view_id`를 비우면 멤버인 모든 영역의 행입니다. 사이드바 최근 문서는 `{page: 1, page_size: 5}`만 보냅니다. 데이터베이스, 검색어, 필터, 정렬이 없는 이 조회는 호출자가 작성한 행만 최신 작성 순으로 최대 5건 돌려줍니다. 같은 조건은 `filters`의 `created_by` `eq` `"me"`로도 지정할 수 있습니다. `view_id`가 있으면 그 데이터베이스로 좁히고, 보기 필터를 요청 필터보다 먼저 적용합니다. 둘 다 AND입니다. 요청 `sorts`가 있으면 보기 정렬 대신 그 정렬을 씁니다. `q`는 제목, 속성 텍스트, 블록에 보이는 글을 찾습니다. 서식 키, 주소, `object_key`는 찾지 않습니다. `page_size` 상한은 100입니다.

연산은 `eq`, `neq`, `contains`, `in`, `gt`, `gte`, `lt`, `lte`, `is_empty`입니다. 사람 속성과 `created_by`, `last_edited_by`의 `"me"`는 호출자 id로 바뀝니다. `in`의 값은 배열입니다. `is_empty`는 `value`가 없어도 됩니다. 필터가 목록이면 모두 AND입니다. 그룹은 `{op: "and"|"or", filters: [...]}`이고, 그 안에 그룹을 한 단계 더 넣을 수 있습니다. 예약 키 `created_at`, `updated_at`, `created_by`, `last_edited_by`는 속성 행 없이 필터와 정렬에 씁니다.

사이드바 검색은 `POST /search`입니다. 본문은 `{workspace_id, q, page, page_size}`이고, 응답 `data`는 `{kind, id, title, database_id, database_slug}`입니다. `kind`는 `record` 또는 `page`입니다. 레코드는 제목, 속성 텍스트, 보이는 블록 글을 보고, 문서 페이지는 이름과 보이는 블록 글을 봅니다.

응답은 `count`, `page`, `page_size`, `data`입니다. `data` 항목은 `id`, `database_id`, `database_slug`, `database_name`, `title`, `icon`, `values`, `created_by_id`, `last_edited_by_id`, `created_at`, `updated_at`입니다. 목록에는 `blocks`가 없습니다.

## 레코드와 블록

`POST /database/{database_id}/record` 생성. 201.

```json
{
  "title": "A/S 접수",
  "icon": "",
  "values": {
    "status": "접수",
    "kind": "A/S",
    "owner": [1],
    "due_date": "2026-04-30",
    "amount": "120000"
  },
  "blocks": [
    {
      "type": "paragraph",
      "content": {"text": "방문 요청"},
      "position": 0,
      "children": []
    }
  ]
}
```

`GET /record/{record_id}` 상세. 목록 필드에 `blocks`가 있습니다.

`PATCH /record/{record_id}` `title`, `icon`, `values`, `blocks`. 없는 키는 유지됩니다. `values` 안의 없는 slug도 유지됩니다.

`DELETE /record/{record_id}` 휴지통으로 옮깁니다. 값과 블록은 남겨 둡니다. 복원은 페이지 문서의 `POST /record/{record_id}/restore`입니다.

블록 조회는 평탄 목록입니다. `parent_id`로 트리를 만듭니다. 생성 본문의 `children`은 저장 후 각 블록의 `parent_id`가 됩니다.

`GET /record/{record_id}/block`

`POST /record/{record_id}/block`

```json
{"type": "paragraph", "content": {"text": "추가 문단"}, "position": 1, "parent_id": null}
```

`PATCH /block/{block_id}` `type`, `content`, `position`, `parent_id`.

`DELETE /block/{block_id}` 그 블록과 하위 블록만 지웁니다. 휴지통에 들어가지 않습니다.

블록 응답은 `id`, `record_id`, `page_id`, `parent_id`, `type`, `content`, `position`, `created_at`, `updated_at`입니다. 레코드 블록은 `page_id`가 비어 있고, 문서 페이지 블록은 `record_id`가 비어 있습니다.

`POST /record/{record_id}/duplicate`는 제목에 ` 복사`를 붙이고 아이콘, 값, 관계, 블록을 복사합니다. 댓글과 활동은 복사하지 않습니다.

관계 `config`에 `two_way: true`를 넣으면 대상 데이터베이스에 반대 속성이 생기고 `synced_property_id`로 서로 묶입니다. 값을 저장하면 반대 링크도 갱신됩니다. `two_way`가 없는 기존 관계는 한 방향입니다.

기본 블록 타입은 `paragraph`, `heading_1`, `heading_2`, `heading_3`, `bulleted_list`, `numbered_list`, `to_do`, `quote`, `divider`입니다. `content.text` 문자열을 그대로 쓸 수 있습니다. 서식, `toggle`, `callout`, `code`, `image`, 본문 표, 다단, 수식, 북마크는 [workspace_page_frontend.md](workspace_page_frontend.md)에 있습니다. 열린 문서의 실시간 반영은 [workspace_collab_frontend.md](workspace_collab_frontend.md)입니다.

## 구현 체크리스트

- 사이드바는 `section_slug`로 묶고, 데이터베이스는 `slug`로 연다. 속성 표는 [koc_pages_frontend.md](koc_pages_frontend.md)다.
- 표 헤더는 `properties`의 `name`, `slug`, `type`, `config.options`를 쓴다.
- 탭은 `views`다. 탭을 누르면 `view_id` 또는 그 `filters`를 조회 본문에 넣는다.
- 통합대장은 `database_slug` 없이 조회하고 `database_name`으로 분류 칸을 채운다.
- 새 행은 `title`과 `values`를 함께 보낸다.
- 수정 요청에는 바뀐 slug만 넣는다. 본문을 저장할 때만 `blocks`를 넣는다.
- 담당자 선택 목록은 `GET /{workspace_id}/member`의 `user_id`만 보낸다. 화면 이름은 `name`으로 붙인다.
- 관계 칸은 읽을 때 객체의 `title`을 보여주고, 저장할 때는 id 배열만 보낸다.
- 행 삭제는 휴지통으로 보내고, 블록만 지운 경우는 바로 없앤다.
- 새 사이드바는 `GET /{workspace_id}/page`의 `parent_id`로 트리를 만든다. `section_slug` 묶음도 같은 폴더로 유지된다.
- 표 검색은 `query`의 `q`, 사이드바 검색은 `POST /search`를 쓴다.
- 관계 칸을 양쪽으로 보이게 할 때만 `config.two_way`를 보낸다.

## 비범위

- Notion.com 동기화, 롤업, 버튼, 글자 단위 병합
- MCP로 삭제, 멤버 변경, 스키마 변경, 댓글, 템플릿, 휴지통, 페이지 생성·수정·이동. 워크스페이스 레코드 도구는 조회, 생성, 수정만 한다. 워크스페이스 검색과 페이지 목록·상세 조회는 MCP에 열려 있다.
- 화면의 자동화 워크봇. 계약은 [workbot_frontend.md](workbot_frontend.md)입니다.
- 앱 안 업무 대화. 계약은 [agent_frontend.md](agent_frontend.md)입니다.
