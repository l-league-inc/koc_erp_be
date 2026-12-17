---
title: 회사 문서함
audience: frontend
---

# 회사 문서함

워크스페이스 멤버가 공유 문서함과 개인 문서함을 폴더로 관리합니다. 파일 바이트는 비공개 S3에 있고, 화면은 이 API의 메타데이터만 사용합니다. 인증은 기존 JWT입니다.

## 유저 플로우

1. `GET /api/v1/document/{workspace_id}/space`로 공유 문서함과 내 개인 문서함을 가져옵니다. 없으면 서버가 만듭니다.
2. 각 공간의 `root_folder_id`를 루트로 두고, `GET /api/v1/document/{workspace_id}/folder?space_id=&parent_id=`로 하위 폴더를 그립니다. `parent_id`를 비우면 루트의 자식입니다.
3. 폴더 안 파일은 `GET /api/v1/document/{workspace_id}/file?folder_id=`입니다.
4. 업로드는 `POST .../upload`로 URL을 받은 뒤, 그 URL에 PUT하고 `POST .../file`로 등록합니다. PUT 헤더 `Content-Type`은 응답의 `content_type`과 같아야 합니다.
5. 다운로드는 `POST .../file/{file_id}/download`의 `url`로 받습니다. 이 호출이 다운로드 이력을 남깁니다. 탐색기 동기화 클라이언트는 `POST .../file/{file_id}/sync-url`을 쓰고, 이 호출은 이력을 남기지 않습니다.
6. 검색은 `GET .../file/search?q=`이고, 이미지만 보려면 `kind=image`를 붙입니다. `kind`는 `image`, `audio`, `video`이고 없으면 전체입니다. 본문은 `GET .../file/{file_id}`의 `extracted_text`입니다.
7. 메일 발송 이력은 `GET .../file/{file_id}/mail`입니다. 문서를 메일에 붙이려면 `POST /api/v1/mail/send`의 `attachments`에 `{"source": "document", "workspace_id", "file_id"}`를 넣습니다. 보내면 이력이 남습니다. 계약은 [mail_frontend.md](mail_frontend.md)에 있습니다.

개인 문서함은 소유자에게만 보입니다. 다른 멤버와 워크스페이스 관리자에게도 404입니다. 폴더와 파일은 같은 문서함 안에서만 옮길 수 있습니다.

## API

기본 경로는 `/api/v1/document/{workspace_id}`입니다.

- `GET /space` 공유 공간과 내 개인 공간. 항목은 `id`, `workspace_id`, `kind`(`shared`/`personal`), `owner_id`, `root_folder_id`
- `GET /folder?space_id=&parent_id=` 하위 폴더
- `POST /folder` `{parent_id, name}` 생성. 201
- `PATCH /folder/{folder_id}` `{name?, parent_id?}` 이름 변경 또는 같은 공간 이동
- `DELETE /folder/{folder_id}` 빈 폴더 삭제. 204
- `POST /upload` `{folder_id, file_name, content_type, size}` → `upload_url`, `object_key`, `content_type`, `expires_in`, `estimated_seconds`
- `POST /file` `{folder_id, object_key, original_filename, content_type, size, content_hash?}` 등록. 201. `content_hash`는 SHA-256 소문자 64자이고, 없으면 빈 문자열입니다
- `GET /file?folder_id=` 폴더 안 파일
- `GET /file/search?q=&kind=` 검색 결과. `kind`는 생략하거나 `image`, `audio`, `video`
- `GET /file/{file_id}` 상세. `extracted_text`, `error` 포함
- `PATCH /file/{file_id}` `{folder_id?, original_filename?}` 같은 문서함 이동 또는 이름 변경. 둘 중 하나 이상
- `DELETE /file/{file_id}` 소프트 삭제. 204. S3 객체는 지우지 않습니다
- `POST /file/{file_id}/download` `{url, expires_in, estimated_seconds}`
- `POST /file/{file_id}/sync-url` `{url, expires_in, estimated_seconds}`. 다운로드 이력을 만들지 않습니다
- `POST /file/{file_id}/upload` `{content_type, size, base_hash}` 내용 교체용 PUT URL. 응답은 업로드 URL과 같고 `estimated_seconds`를 포함합니다. `base_hash`가 현재 `content_hash`와 다르면 409
- `POST /file/{file_id}/content` `{object_key, content_type, size, base_hash, content_hash}` 교체 확정. 해시를 바꾸고 색인을 다시 겁니다. 불일치하면 409
- `POST /file/{file_id}/reindex` 올린 사람만. 상세와 같은 응답
- `GET /file/{file_id}/mail` 발송 이력
- `POST /upload-link` `{folder_id?, space_kind?}` → `url`, `direct_url`, `expires_in`(1800), `folder_id`, `space_kind`, `location`. `url`은 로그인 없이 여는 업로드 페이지 주소이고, `direct_url`은 AI가 파일을 보내는 주소라 앱 화면에서는 쓰지 않습니다. `folder_id`가 없으면 `space_kind`(`shared`/`personal`, 기본 `personal`)의 최상위 폴더입니다
- `POST /attachment` `{files, folder_id?, space_kind?}` ChatGPT 대화에 첨부했거나 ChatGPT가 만든 파일 저장. MCP 전용이라 앱 화면에서는 쓰지 않습니다
- `POST /text` `{file_name, content, folder_id?, space_kind?}` 텍스트 파일 저장. 201
- `GET /sync-cursor?space_id=` `{cursor}` 현재 변경 커서. 변경이 없으면 0
- `GET /changes?space_id=&cursor=` `{changes, next_cursor}` 커서 이후 변경. 한 번에 최대 200건

변경 항목은 `id`, `space_id`, `entity`(`folder`/`file`), `entity_id`, `op`(`upsert`/`delete`), `payload`, `created_at`입니다. 폴더 payload는 `name`, `parent_id`, `is_root`, `path`입니다. 파일 payload는 `folder_id`, `original_filename`, `content_type`, `size`, `content_hash`, `path`입니다. 최초 연결은 `sync-cursor`를 받은 뒤 폴더·파일 목록으로 트리를 만들고, 그 커서 이후만 `changes`로 따라갑니다.

파일 항목은 `id`, `workspace_id`, `space_id`, `space_kind`, `folder_id`, `original_filename`, `content_type`, `size`, `uploaded_by_id`, `path`, `index_status`, `index_source`, `description_ko`, `tags_ko`, `content_hash`, `created_at`, `updated_at`입니다. 상세만 `extracted_text`, `error`가 있습니다. 같은 폴더의 파일 이름은 하나만 허용합니다.

`index_status`는 `pending`, `processing`, `ready`, `failed`, `skipped`입니다. `index_source`는 `local` 또는 `llm`입니다. 50MB를 넘는 파일은 저장만 하고 본문을 읽지 않습니다. 이때 `index_status`는 `skipped`이고 `error`는 `50MB를 넘는 파일은 본문을 읽지 않습니다.`입니다. 공유 문서함의 PDF, DOCX, HWP, HWPX, txt, md, csv는 본문을 추출한 뒤 언어 모델로 요약합니다. 본문의 NUL과 서로게이트는 제거한 뒤 저장합니다. 암호가 걸린 PDF는 빈 암호로 한 번 연 뒤, 열리지 않으면 `skipped`이고 `error`는 `암호가 걸린 PDF라 본문을 읽지 못했습니다.`입니다. 암호가 걸린 한글 문서는 읽지 못해 색인이 실패합니다. 공유 문서함의 이미지는 장면을 설명하고, 영상은 중간 장면을 설명하고, 오디오는 앞부분을 전사한 뒤 요약합니다. 개인 문서함은 본문을 추출할 수 있는 파일만 저장하고 언어 모델을 호출하지 않습니다. 그 외 형식은 `skipped`입니다.

검색 항목은 `id`, `original_filename`, `folder_id`, `folder_path`, `content_type`, `space_kind`, `media_kind`, `tags_ko`, `index_status`, `description_ko`, `score`입니다. `media_kind`는 `image`, `audio`, `video`이고 그 외 파일은 빈 문자열입니다. 공유 문서와 내 개인 문서만 나옵니다. 잘못된 `kind`는 400입니다.

파일 크기는 1바이트 이상 1GB 이하입니다. `estimated_seconds`는 10Mbps로 옮길 때 예상 시간(초)입니다. 올리거나 받기 전에 이 값으로 남은 시간을 안내합니다. `expires_in`은 그 주소가 살아있는 시간입니다. 작은 파일은 300초이고, 큰 파일은 더 길어 최대 2시간입니다. `expires_in`이 지나면 URL 발급부터 다시 합니다. `object_key`는 업로드 응답 값을 그대로 등록 API에 넣습니다.

메일 이력 항목은 `id`, `file_id`, `sender_id`, `recipients`, `subject`, `status`(`pending`/`sent`/`failed`), `sent_at`, `error`, `created_at`입니다.

없는 워크스페이스는 404, 비멤버는 403입니다. 다른 사람의 개인 문서함·폴더·파일은 404입니다. 같은 이름 폴더·파일, 빈 이름, Windows에서 쓸 수 없는 이름(`\ / : * ? " < > |`, 끝의 공백·마침표, `CON` 같은 예약어), 다른 문서함으로의 이동, 비어 있지 않은 폴더 삭제는 400입니다. 내용 교체의 `base_hash`가 현재 해시와 다르면 409입니다. 올린 사람이 아닌 멤버의 삭제는 403이고, 소유자와 관리자는 공유 문서를 지울 수 있습니다.

## 구현 체크리스트

- 문서함 진입 시 `space`를 먼저 호출하고, 공유와 개인을 `kind`로 나눕니다.
- 폴더 트리는 `root_folder_id`와 `parent_id`로 펼칩니다. 루트 폴더는 목록에 다시 그리지 않습니다.
- 업로드는 URL 발급, PUT, 등록 순서입니다. PUT 전에 `estimated_seconds`로 예상 시간을 보여 줍니다. 등록 응답의 `index_status`가 `pending`이면 색인 중입니다. 50MB를 넘는 파일의 `skipped`는 실패가 아니라 본문을 읽지 않은 상태입니다.
- 다운로드 버튼은 `download` POST를 호출한 뒤 받은 URL로 이동합니다.
- 검색 결과에서 상세로 들어가면 `extracted_text`를 미리보기로 씁니다. 미디어만 보여 줄 때는 `kind`를 붙입니다.
- 메일 이력 화면은 목록 API를 붙입니다. 문서의 메일 보내기는 그 문서를 첨부로 고른 메일 쓰기 화면을 엽니다.

## MCP

문서함 조회, 검색, 상세, 다운로드, 업로드는 MCP에 열려 있습니다. 폴더 생성, 수정, 내용 교체, 삭제, 재색인, 동기화 URL은 열리지 않습니다.

업로드 도구는 다섯 개입니다. 대화에 첨부한 파일, AI가 만든 파일, 텍스트는 바로 저장하고, 업로드 페이지는 바로 저장할 수 없을 때 씁니다. 앱별 사용법은 [claude_code_plugin.md](claude_code_plugin.md)에 있습니다.

- `document_upload_link`: 업로드 페이지(`/media/upload/{token}`) 링크를 만듭니다. 링크는 30분 동안 올리기만 되고, 파일 조회·삭제는 못 합니다. 처음 저장 위치는 링크를 만들 때 정한 폴더이고, 페이지의 **폴더 바꾸기**로 같은 문서함의 다른 폴더를 고를 수 있습니다. 공유 링크로 개인 문서함을, 개인 링크로 공유 문서함을 고를 수는 없습니다. 파일은 만든 사람 이름으로 저장됩니다. 파일을 올릴 때마다 계정 상태, 멤버 여부, 폴더 권한을 다시 확인합니다. 링크를 가진 사람은 누구나 그 문서함에 올리고 폴더 이름을 볼 수 있습니다.
- `document_upload_link`의 `direct_url`: Claude가 만든 파일을 `curl --fail-with-body -F 'file=@파일' '<direct_url>'` 한 번으로 저장합니다. `POST /api/v1/document-link/{token}/file`이 저장과 등록을 함께 하고 201과 저장 위치를 돌려줍니다. 링크를 만들 때 정한 폴더에 저장하고, 파일마다 100MB까지이며, 권한 확인과 만료는 업로드 페이지와 같습니다.
- `document_upload_attachment`: 사용자가 첨부했거나 ChatGPT가 대화에서 만든 파일을 ChatGPT가 `files`에 임시 주소로 넣으면 서버가 내려받습니다. 10개, 파일마다 100MB, 전체 100초까지입니다. 일부가 실패해도 나머지는 저장하고 `saved`와 `failed`로 나눠 돌려줍니다. 주소는 `MCP_ATTACHMENT_HOSTS`(기본 `oaiusercontent.com`)의 https만 받습니다.
- `document_save_text`: 글로 된 내용을 txt, md, csv, tsv, json 파일로 바로 저장합니다. 1MB까지입니다. csv와 tsv는 Excel에서 한글이 깨지지 않게 BOM을 붙입니다.
- `document_upload`, `document_register`: 앱의 업로드 URL 발급, 등록과 같은 API입니다. MCP로 등록하면 저장소에 같은 크기의 파일이 있는지 확인하고 없으면 400입니다.

링크, 첨부, 텍스트는 같은 이름이 있으면 덮어쓰지 않고 `이름 (2).확장자`로 저장합니다. 업로드 페이지는 `GET /api/v1/document-link/{token}/folder?folder_id=`, `POST /api/v1/document-link/{token}/ticket`, `POST /api/v1/document-link/complete`를 쓰며, 앱 화면에서는 쓰지 않습니다.

검색의 `media_kind`로 이미지, 오디오, 영상을 구분합니다. 공유 문서함 이미지는 장면 설명, 오디오는 앞 180초 전사, 영상은 장면 설명이 상세 `extracted_text`에 있습니다. 영상 `description_ko`는 첫 장면만입니다. 개인 문서함 미디어는 색인하지 않아 본문이 비어 있습니다. 다운로드는 첨부 URL이고, 그 주소로 내용을 읽지 않습니다.

MCP의 `document_download`는 앱과 달리 S3 주소 대신 `/media/download/{token}` 링크를 돌려줍니다. ChatGPT가 링크에 `utm_source`를 붙이거나 긴 주소의 글자를 바꾸면 S3 서명이 깨지기 때문입니다. 링크를 열면 계정 상태와 문서 권한을 다시 확인하고 S3 주소로 302 이동합니다. 30분 뒤 만료되고, 그동안은 링크를 가진 사람이면 누구나 그 파일을 받을 수 있습니다. 앱 화면의 다운로드 응답은 그대로입니다.

## 비범위

- 개인 문서를 공유 문서함으로 옮기기
- 폴더별 추가 공유 대상
- hwp, xls, ppt
- 개인 문서함의 이미지 설명과 음성 전사
- 기존 `company_docs` Google Drive 링크 데이터베이스 교체
