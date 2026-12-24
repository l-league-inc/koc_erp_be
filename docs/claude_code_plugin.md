---
title: Claude Code 플러그인
---

# Claude Code 플러그인

Claude Code에서 KOC ERP MCP(`/mcp`)를 쓰는 사내 플러그인입니다(현재 0.3.4). 도구 목록, 권한 원칙, 제한은 ChatGPT 커넥터와 같습니다. [workspace.md](workspace.md)의 MCP 절을 보세요.

| 항목 | 값 |
|------|----|
| 마켓플레이스 | 저장소 루트 `.claude-plugin/marketplace.json` (이름 `koc-erp`) |
| 플러그인 | `clients/claude-plugin/koc-erp/` |
| MCP 주소 | `https://kocerpbe-main.up.railway.app/mcp` |
| OAuth client_id | `koc-erp-claude-code` (시크릿 없음, `MCP_CLAUDE_CODE_CLIENT_ID`) |

## 설치

이 GitLab 저장소를 읽을 수 있는 git 인증이 필요합니다.

```
/plugin marketplace add https://gitlab.com/lleague-dev/koc_erp_be.git
/plugin install koc-erp@koc-erp
```

설치 후 `/mcp`에서 `koc-erp`를 골라 인증합니다. 브라우저에 KOC ERP 로그인 화면이 열리고, 이메일·카카오·애플로 로그인하면 Claude Code로 돌아옵니다. 셸에서는 `claude mcp login koc-erp`도 됩니다.

도구 이름은 `mcp__plugin_koc-erp_koc-erp__<도구>` 형태입니다. `<도구>`는 `attendance_clock_in`, `leave_request`, `approval_decide`처럼 업무 이름입니다. 0.1.0의 `get_api_v1_...` 자동 이름은 0.2.0에서 모두 바뀌었습니다. 권한 규칙에 도구 이름을 적어 두었다면 새 이름으로 고칩니다.

## 스킬

플러그인 `skills/`에 업무 절차가 있습니다. Claude가 요청에 맞는 스킬을 골라 읽습니다.

| 스킬 | 하는 일 |
|------|---------|
| `attendance` | 출근 등록, 퇴근 등록, 오늘 상태, 야근 신청 |
| `leave` | 연차 잔여, 휴가·출장·지출·구매 신청, 출장 취소·취소 요청 |
| `approval` | 관리자 결재 대기 확인, 승인·반려(대상과 결과를 확인받은 뒤 한 건씩) |
| `workspace-records` | 레코드 조회·생성·수정, 댓글, 문서 페이지, 대시보드 |
| `media` | 미디어(회사 문서함)에 파일 올리기, 찾아서 내려받기 |
| `documents-mail` | 회사 문서 검색·읽기, 메일 조회·검색·첨부 받기·발송(PC 파일은 메일 업로드 링크로 바로 첨부, 회사 대표 메일로 보내기), 견적서 작성·발송 |

## 미디어 올리기·받기

앱 사이드바의 미디어는 회사 문서함입니다. 쓰는 앱에 따라 올리는 방법이 다릅니다.

| 앱 | 사용자가 하는 일 | 도구 |
|----|------------------|------|
| ChatGPT | "보고서를 Word로 만들어서 공유 문서함에 저장해줘", 또는 파일을 첨부하고 "공유 문서함에 저장해줘" | `document_upload_attachment` (10개, 파일마다 100MB) |
| 모두 | "방금 회의록을 회의록.md로 공유 문서함에 저장해줘" | `document_save_text` (txt·md·csv·tsv·json, 1MB) |
| Claude Desktop, claude.ai | "보고서를 Word로 만들어서 공유 문서함에 저장해줘" (아래 네트워크 설정 필요) | `document_upload_link`의 `direct_url`로 `curl` (파일마다 100MB) |
| Claude Code | "이 폴더의 사진.png 미디어에 올려줘" | 위와 같음. 100MB를 넘으면 `document_upload` → `curl` → `document_register` (1GB) |
| 바로 저장이 안 될 때, 큰 파일 | "미디어에 파일 올릴래" → 받은 링크를 열어 폴더를 고르고 파일을 끌어다 놓기 | `document_upload_link`의 `url` (30분, 파일마다 1GB) |

받기는 모두 같습니다. "○○ 파일 받아줘"라고 하면 `document_download`의 링크를 보여 줍니다. 링크는 30분 뒤 만료됩니다.

ChatGPT는 도구 목록을 저장해 두므로, 서버를 배포한 뒤 커넥터 설정에서 도구를 새로고침해야 새 도구가 보입니다. Claude 플러그인은 0.3.4로 올려야 바로 저장하는 `media` 스킬이 들어옵니다. 계약은 [document_frontend.md](document_frontend.md)의 MCP 절에 있습니다.

### Claude가 만든 파일을 바로 저장하려면 (관리자, 한 번)

claude.ai와 Desktop은 파일을 Anthropic의 작업 공간에서 만들고, 이 공간은 기본으로 외부 주소에 접속하지 못합니다. Team·Enterprise는 Owner가 **Organization settings → Capabilities**에서 코드 실행과 파일 만들기를 켜고, 네트워크를 **package managers and specific domains**로 바꾼 뒤 `kocerpbe-main.up.railway.app`을 추가합니다. 설정하지 않으면 Claude가 업로드 페이지 링크를 대신 보여 줍니다.

**All domains**는 쓰지 않습니다. 대화 내용이 다른 서버로 새어 나갈 수 있습니다. API 주소가 바뀌면 이 도메인도 바꿉니다.

## Claude Desktop · claude.ai

같은 플러그인을 zip으로 올립니다. 유료 요금제(Pro, Max, Team, Enterprise)만 됩니다.

1. `clients/claude-plugin/koc-erp/` 내용을 zip으로 묶습니다. zip 최상위에 `.claude-plugin/plugin.json`, `.mcp.json`, `skills/`가 있어야 합니다. 결과물은 `clients/claude-plugin/dist/koc-erp-<버전>.zip`(git 제외)에 둡니다.
2. Claude Desktop 왼쪽 **Customize → Plugins → Add → Upload plugin**에서 zip을 고릅니다.
3. 플러그인 화면의 **Connectors**에서 `koc-erp`를 **Connect**하고 KOC ERP 계정으로 로그인합니다.

Team·Enterprise는 Owner가 **Publish to org**로 조직에 배포할 수 있습니다.

Desktop은 Anthropic 클라우드(`160.79.104.0/21`)에서 서버로 접속하고, 로그인 결과를 `https://claude.ai/api/mcp/auth_callback`으로 받습니다. 메타데이터의 `registration_endpoint`(`/oauth/register`)로 클라이언트를 자동 등록(DCR)합니다. `.mcp.json`의 `oauth.clientId`를 읽으면 `koc-erp-claude-code`로 붙어도 됩니다.

## 인증 방식

- Claude Code는 `http://localhost:{임의 포트}/callback`으로 인가 코드를 받습니다.
- `koc-erp-claude-code` 클라이언트만 루프백(`localhost`, `127.0.0.1`, `[::1]`) `http` 리다이렉트를 쓸 수 있습니다. 포트는 고정하지 않습니다. 이 클라이언트가 쓸 수 있는 HTTPS 리다이렉트는 `https://claude.ai/api/mcp/auth_callback` 하나뿐입니다. ChatGPT 클라이언트와 동적 등록 클라이언트는 루프백을 쓸 수 없습니다.
- `https://claude.ai/api/mcp/auth_callback`은 허용 목록에 고정으로 들어 있어 DCR 등록에도 쓸 수 있습니다.
- 시크릿이 없는 공개 클라이언트라 PKCE S256으로만 보호합니다. 토큰 요청에 `client_secret`이 없어도 됩니다.
- refresh 토큰은 갱신할 때마다 새로 발급하고 이전 값은 `invalid_grant`로 거절합니다. ChatGPT 클라이언트는 기존처럼 같은 refresh 토큰을 유지합니다.
- 액세스 토큰은 기존 MCP 토큰과 같습니다(`aud`가 MCP 주소, main 3일).
- `MCP_CLAUDE_CODE_CLIENT_ID`를 빈 값으로 두면 이 클라이언트를 끕니다.

## 도메인을 바꿀 때

`api.koc-erp.co.kr`로 돌아가면 `MCP_RESOURCE_URL`과 함께 플러그인 `.mcp.json`의 `url`을 바꾸고 `plugin.json`의 `version`을 올립니다. 사용자는 `/plugin marketplace update koc-erp` 후 다시 로그인합니다. 리소스 주소가 다르면 인가 요청이 `invalid_target`으로 거절됩니다.

## 주의

- 견적서 `docx_base64`·`pdf_base64`는 응답이 큽니다. 클라이언트가 도구 결과 길이를 자르면 파일이 깨질 수 있습니다.
- 여러 Claude Code 세션이 동시에 refresh하면 한쪽이 `invalid_grant`를 받을 수 있습니다. 그때는 `/mcp`에서 다시 로그인합니다.
- `approval_decide`는 destructive, `mail_send`·`estimate_send`는 open world·destructive로 표시되고, 설명에도 사용자 확인을 받으라고 적혀 있습니다. Claude Code 권한 설정에서 이 세 도구는 항상 허용(allow)에 넣지 않는 것을 권합니다.
