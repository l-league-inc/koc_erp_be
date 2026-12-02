---
name: documents-mail
description: KOC ERP 회사 문서함 검색·읽기, 메일 조회·발송, 견적서 작성·발송을 할 때 씁니다.
---

# 문서·메일·견적

## 회사 문서
- `document_search`로 찾고 `document_get`의 `extracted_text`로 내용을 읽습니다. 이미지·음성·영상은 `kind`로 고릅니다.
- `document_download`는 첨부 URL만 줍니다. 내용을 읽으려고 부르지 않습니다.

## 메일
- `mail_accounts`로 연결된 계정을 확인하고 `mail_list`·`mail_get`으로 읽습니다.
- `mail_send`는 실제로 메일을 보냅니다. 받는 사람, 제목, 본문을 보여 주고 확인을 받은 뒤 한 번만 부릅니다.

## 견적서
1. `estimate_draft`(또는 말로 지시하면 `estimate_from_instruction`)로 미리보기와 `draft`를 받습니다. 합계는 서버 값입니다.
2. PDF가 필요하면 같은 `draft`로 `estimate_pdf`를 부릅니다.
3. 메일로 보낼 때는 받는 사람과 제목을 확인받고 `estimate_send`에 `draft`를 그대로 넣습니다. 한 번만 부릅니다.
