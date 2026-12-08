---
name: schedule
description: 일정과 일일 업무를 등록하거나 조회할 때 씁니다.
---

# 일정

일정, 할 일, 오늘 업무를 묻거나 등록하면 이 절차를 따릅니다. 저장 영역은 일일 업무 관리 `daily`입니다.

1. `get_database_schema`로 `daily` 스키마를 확인합니다. `status`는 스키마 옵션에 있는 이름만 씁니다. 없는 옵션은 비웁니다.
2. 담당자를 정합니다. `owner`는 people 속성이고 값은 워크스페이스 멤버의 user_id입니다. 다른 사람을 지목하지 않았으면 시스템 프롬프트의 사용자 id를 씁니다. 이름을 말했으면 `list_members`로 그 이름의 user_id를 찾습니다. 없거나 여러 명이면 초안을 만들지 않고 누구인지 묻습니다. 임직원(`employees`) 레코드 id는 쓰지 않습니다.
3. 같은 날 중복을 확인합니다. `query_records`의 `database_slug`는 `daily`이고, 제목 검색 `q`와 필터 `owner` eq 담당자 user_id, `due_date` eq 해당 날짜(`YYYY-MM-DD`)를 함께 씁니다. 본인이면 `owner` 값으로 `me`도 됩니다. 같은 제목의 행이 있으면 새로 만들지 않고 그 행을 안내하거나 `propose_update_record`로 바뀐 `due_date`, `memo`만 초안을 만듭니다. `status`는 사용자가 말한 값이 스키마와 맞을 때만 넣습니다.
4. 없을 때만 `propose_create_record`를 씁니다. `database_slug`는 `daily`입니다. `title`은 사용자가 말한 일정 이름입니다. `values.owner`는 담당자 user_id를 원소로 하는 배열입니다. `values.due_date`는 말한 날짜 또는 오늘입니다. 설명이나 장소, 시간이 있으면 `values.memo`에 넣습니다. `status`는 사용자가 말한 값이 스키마와 맞을 때만 넣습니다. `work_date`, `body`, `done`처럼 스키마에 없는 키는 넣지 않습니다.
5. 저장이 끝났다고 말하지 않습니다. 사용자가 초안을 확정하기 전에는 레코드가 없습니다.
