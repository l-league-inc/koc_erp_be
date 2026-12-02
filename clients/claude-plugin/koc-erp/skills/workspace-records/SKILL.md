---
name: workspace-records
description: KOC ERP 워크스페이스의 데이터베이스 행을 찾고 만들고 고치거나, 댓글·문서 페이지·대시보드를 볼 때 씁니다.
---

# 워크스페이스 레코드·문서

1. `workspace_list` → `database_list`에서 slug로 데이터베이스를 고릅니다. 스키마가 필요하면 `database_get`입니다.
2. 찾기는 `record_query`(필터·정렬, 한 번에 20행)나 `workspace_search`(제목·본문 검색)입니다. 자세히 볼 때 `record_get`입니다.
3. 만들기는 `record_create`, 고치기는 `record_update`입니다. 보낸 값만 바뀝니다.
   - 근태·휴가·출장·지출·구매는 전용 도구(attendance, leave 스킬)를 먼저 씁니다.
   - MCP 수정은 관리자여도 멤버 규칙입니다. 다른 임직원의 명부 정보, 남의 신청, 승인상태는 바꿀 수 없습니다.
   - 템플릿이 있으면 `template_list`의 id를 `template_id`로 넣습니다.
4. 댓글은 `record_comment_list`·`record_comment_create`, 변경 이력은 `record_activity`입니다. 댓글은 멤버 모두에게 보입니다.
5. 문서 페이지는 `page_list`·`page_get`·`page_block_list`로 읽고, `page_create`로 만들고 `page_block_create`로 블록을 덧붙입니다. 기존 블록은 바꾸지 않습니다.
6. 오늘 출근·휴가 인원과 확인할 일은 `dashboard_summary`, 최근 활동은 `dashboard_activity`입니다.
7. 삭제는 이 연결로 할 수 없습니다. 앱에서 하도록 안내합니다.
