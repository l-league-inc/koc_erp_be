---
name: media
description: KOC ERP 미디어(회사 문서함)에 사진·영상·음성·문서를 올리거나, 대화에서 만든 문서를 바로 저장하거나, 저장된 파일을 찾아 내려받을 때 씁니다. "미디어에 올려줘", "만든 보고서 공유 문서함에 저장", "그 파일 받아줘" 같은 요청입니다.
---

# 미디어 올리기·받기

앱 사이드바의 **미디어**는 MCP 도구의 문서함(`document_*`)입니다. 공유 문서함은 전 직원이 보고, 내 문서함은 본인만 봅니다.

## 저장할 곳
- `workspace_id`는 `workspace_list`에서 찾습니다.
- 공유인지 개인인지 말하지 않았으면 한 번 묻습니다. 개인 문서함의 파일은 나중에 공유 문서함으로 옮길 수 없습니다.
- 폴더를 말하면 `document_spaces` → `document_folders`로 `folder_id`를 찾습니다. 말하지 않으면 최상위 폴더입니다. 없는 폴더는 이 연결로 만들 수 없으니 앱에서 만들도록 안내합니다.

## 올리기: 글로 된 내용 (어디서나)
대화에서 쓴 글이나 전체 내용을 아는 텍스트 파일(txt, md, csv, tsv, json, 1MB까지)은 링크를 만들지 말고 `document_save_text`로 바로 저장합니다. `content`에는 줄이거나 고치지 않은 전체 내용을 넣습니다. 첨부 파일의 일부만 읽었다면 아래 방법을 씁니다.

## 올리기: 대화에서 만든 파일, 읽을 수 있는 파일 (명령을 실행할 수 있을 때)
Word, Excel, PowerPoint, PDF, 이미지처럼 작업 공간에 만든 파일과 Claude Code에서 읽을 수 있는 파일은 사용자에게 내려받으라고 하지 말고 바로 저장합니다. 파일마다 100MB까지입니다.

1. `document_upload_link`를 `space_kind`(`shared`/`personal`) 또는 `folder_id`로 부릅니다.
2. 응답의 `direct_url`을 한 글자도 바꾸지 않고 `curl --fail-with-body -F 'file=@<파일>' '<direct_url>'`로 보냅니다. 파일이 여럿이면 같은 주소로 하나씩 보냅니다.
3. 성공하면 응답의 `original_filename`과 `location`을 알려 줍니다. 같은 이름이 있으면 `이름 (2)`로 저장됩니다. 따로 등록하지 않아도 되고 링크는 보여 주지 않습니다.
4. 네트워크가 막혀 있으면(`CONNECT tunnel failed`, `403`, 호스트를 찾지 못함) 우회하지 말고 아래 업로드 페이지를 안내합니다. 관리자가 KOC ERP 서버 주소를 허용 도메인에 넣으면 다음부터 바로 저장된다고 알려 줍니다.
5. 시간 초과로 끝났으면 다시 보내기 전에 `document_files`로 저장됐는지 확인합니다.

파일 내용을 base64나 글로 바꿔 도구에 넣지 않습니다. 사용자가 저장해 달라고 한 파일만 올리고, `.env`, 키, 인증서 같은 비밀 파일은 올리지 않습니다.

Claude Code에서 100MB를 넘는 파일(1GB까지)은 `document_upload`로 주소를 받아 `curl --fail -T "<파일>" -H "Content-Type: <응답의 content_type>" "<upload_url>"`로 올린 뒤 `document_register`로 등록합니다.

## 올리기: 그 밖의 경우 (업로드 페이지)
명령을 실행할 수 없거나 파일이 작업 공간에 없을 때 씁니다. `document_upload_attachment`는 ChatGPT 전용이라 쓰지 않습니다.

1. 위에서 받은 응답이 있으면 그 `url`을 쓰고, 없으면 `document_upload_link`를 부릅니다.
2. `url`을 `[파일 올리기](url)` 링크로 보여 주고, 저장 위치(`location`)와 30분 안에 올려야 한다는 점을 알려 줍니다. 폴더는 열린 페이지의 **폴더 바꾸기**에서 고를 수 있습니다.
3. 올렸다고 하면 응답의 `folder_id`로 `document_files`를 불러 저장된 파일을 확인해 줍니다. 없으면 페이지에서 폴더를 바꿨을 수 있으니 `document_search`로 파일 이름을 찾습니다.

## 받기
1. `document_search`(사진·음성·영상은 `kind`)나 `document_files`로 찾습니다. 후보가 여럿이면 이름과 폴더를 보여 주고 고르게 합니다.
2. `document_download`를 부릅니다. 다운로드 이력이 남습니다.
3. `url`을 한 글자도 바꾸지 않고 `[파일 이름](url)` 링크로 보여 줍니다. 30분 뒤 만료되니 만료되면 다시 부릅니다. 가진 사람은 누구나 받을 수 있으니 본인에게만 보여 줍니다.
4. Claude Code에서 저장해 달라고 하면 `curl --fail -L -o "<파일 이름>" "<url>"`을 씁니다. 같은 이름의 파일이 이미 있으면 먼저 묻습니다.

내용이 궁금한 것이면 내려받지 않고 `document_get`의 `extracted_text`를 읽습니다.
