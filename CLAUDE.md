---
name: KOC ERP API 백엔드 개발 지침
description: KOC ERP API 백엔드 개발을 위한 역할, 프로젝트 설명, 개발환경, 코드 구현 규칙, 목차를 담은 지침 문서입니다.
applyTo: "**"
---

# 역할
- 당신은 Python 3.10+ 및 Django-Ninja를 사용하는 API 백엔드 전문가입니다.
항상 명시적인 타입 힌팅을 사용하고, 비즈니스 로직과 API 라우팅 레이어를 엄격하게 분리하여 코드를 작성합니다.

# 프로젝트 간단 설명
- 프로젝트명: KOC ERP
- 프로젝트 간단 설명: KOC ERP 백엔드 API
- 타겟 사용자: KOC ERP 사용자

# 개발환경
- Django-Ninja
- Python


# 코드 구현 규칙
- Django-Ninja의 Docs를 최대한 참고하여 작성
- Django-Ninja의 ModelSchema를 사용

# 문서 위키

관리자 계정으로 `/wiki/` 에 로그인하면 `docs/` 마크다운을 열람할 수 있습니다 (`/wiki/login/`).  
위키 CMS를 따로 편집하지 마세요. **문서를 `docs/`에 추가·수정하면 위키가 그대로 반영됩니다.**

프론트 전달이 필요한 API/계약 변경이면 `{주제}_frontend.md` 를 쓰고 YAML frontmatter (`title`, `audience: frontend`)를 붙인 뒤, 아래 목차에 행을 추가하세요.

# 목차

| 문서 | 설명 |
|------|------|
| [models.md](../docs/models.md) | CommonModel, 소프트 삭제, 마이그레이션 절차, UniqueConstraint |
| [api-design.md](../docs/api-design.md) | 라우터 등록, 인증, 페이지네이션, 에러 응답, 파일 업로드 |
| [workspace.md](../docs/workspace.md) | Notion형 워크스페이스 모델, 권한, MCP 도구·권한 원칙, Hermes |
| [claude_code_plugin.md](../docs/claude_code_plugin.md) | Claude Code·Desktop 플러그인 설치, 업무 스킬, 루프백·claude.ai OAuth, DCR, refresh 회전 |
| [workspace_frontend.md](../docs/workspace_frontend.md) | KOC 워크스페이스 기본정보(세금계산서 칸)·데이터베이스·레코드·조회 계약 |
| [koc_pages_frontend.md](../docs/koc_pages_frontend.md) | 기본 페이지 묶음, CSV 데이터베이스 속성, 통합관리대장 |
| [workspace_page_frontend.md](../docs/workspace_page_frontend.md) | 페이지 아이콘, 서식 블록, 댓글, 활동, 보기, 템플릿, 휴지통 |
| [workspace_members_frontend.md](../docs/workspace_members_frontend.md) | 관리자 유저 등록, 워크스페이스 멤버 등록·역할·제외, 내보내기와 퇴사 처리 구분 |
| [workspace_page_access_frontend.md](../docs/workspace_page_access_frontend.md) | 직원별 숨긴 페이지 저장·조회, 서버가 막는 범위, 사이드바 적용 |
| [workspace_realtime_frontend.md](../docs/workspace_realtime_frontend.md) | 워크스페이스 WebSocket 변경 알림 |
| [workspace_collab_frontend.md](../docs/workspace_collab_frontend.md) | 문서방 블록 동기화와 커서 |
| [workspace_block_sync_frontend.md](../docs/workspace_block_sync_frontend.md) | 문서·레코드 본문 통째 저장, `base_seq` 충돌, 개정 간격 |
| [agent_frontend.md](../docs/agent_frontend.md) | 앱 안 업무 대화, 스킬, 초안 확정, 업무 가이드 패널(skill·collected·asking) |
| [workbot_frontend.md](../docs/workbot_frontend.md) | 워크봇 저장, 실행, 통계 |
| [workbot_chat_frontend.md](../docs/workbot_chat_frontend.md) | 워크봇 대화방 기록, 문장으로 봇 고르기(run·select·draft·reply), 실행 진행 단계, 구조화 결과·후속 동작 |
| [document_frontend.md](../docs/document_frontend.md) | 회사 문서함(미디어), 공유·개인 폴더, 색인, 다운로드·메일 이력, MCP 업로드 링크·대화 첨부 |
| [koc_drive_frontend.md](../docs/koc_drive_frontend.md) | Windows 탐색기 동기화, 플레이스홀더, 충돌 |
| [voice_frontend.md](../docs/voice_frontend.md) | 음성 등록, 비공개 S3 presigned 업로드·재생 |
| [mail_frontend.md](../docs/mail_frontend.md) | Daum·Naver 메일 계정, IMAP 조회·검색, 첨부 다운로드 링크, 보낸 메일함, SMTP 발송, 회사 대표 메일로 보내기, 발송 첨부(받은 메일·문서함·PC 파일), AI 답장 초안·대화 묶기, 에이전트·MCP |
| [estimate_frontend.md](../docs/estimate_frontend.md) | 견적서 초안, 미리보기, PDF, 선택 메일 |
| [repair_frontend.md](../docs/repair_frontend.md) | 수리내역서 미리보기·발급·취소, 교체 부품 재고 차감, 재고 부족 확인, A/S 대장 갱신 |
| [attendance_frontend.md](../docs/attendance_frontend.md) | 출근·퇴근 버튼, 오늘 상태, 출장 복귀 버튼(근무 중 유지), 야근 신청·관리자 승인 |
| [employee_frontend.md](../docs/employee_frontend.md) | 임직원 재직·휴직·퇴사, 퇴사 시 로그인 차단·정지 계정 로그인 안내, 퇴사·복직 API |
| [leave_frontend.md](../docs/leave_frontend.md) | 연차 총·잔여 계산, 입사일·회계연도 기준, 사용일수 미리보기, 오전·오후 반차, 휴가 신청·승인, 대표 추가 부여 |
| [dashboard_frontend.md](../docs/dashboard_frontend.md) | 홈 대시보드: 출근·휴가 인원, 확인이 필요한 항목, 최근 활동, 메일 요약·긴급 메일, 임직원 연차 |
| [approval_frontend.md](../docs/approval_frontend.md) | 출장·지출·구매 신청, 결재 대기 목록, 승인·반려(휴가·야근 포함), 반려 사유 |
| [notice_frontend.md](../docs/notice_frontend.md) | 공지사항 쓰기 권한, 고정, 읽음 처리·집계, 안 읽은 수, 전 직원 알림 |
