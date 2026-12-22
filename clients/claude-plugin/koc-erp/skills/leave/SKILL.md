---
name: leave
description: KOC ERP 연차 잔여 확인, 휴가 신청, 출장 신청·취소, 지출 신청, 구매 요청을 할 때 씁니다.
---

# 휴가·출장·지출·구매 신청

모든 신청은 본인 이름으로만 올라가고 상태는 대기입니다. 다른 사람 대신 신청할 수 없습니다.

## 휴가
1. `leave_balance`로 잔여를 먼저 보여 줍니다.
2. `leave_request`에 휴가유형(연차, 반차 등), 시작일, 종료일, 사유를 넣습니다. 반차는 하루입니다.
3. 409는 잔여 부족입니다. 남은 일수를 알려 주고 다시 부르지 않습니다.

## 출장
- `trip_request`에 출장지, 목적, 시작일, 종료일(없으면 시작일), 예상 경비(말했을 때만)를 넣습니다.
- 같은 날 시작하는 출장이 이미 있으면 409입니다. 기존 건을 `record_query`(database_slug `trip`)로 찾아 보여 줍니다.

## 출장 취소
1. 취소할 출장을 `record_query`(database_slug `trip`)로 찾아 건명·기간을 보여 주고 확인을 받습니다.
2. `trip_cancel_status`로 `cancel_mode`를 봅니다. `cancel`이면 바로 취소되고, `request`면 승인된 출장이라 관리자에게 취소 요청이 간다고 알려 줍니다. 빈 문자열이면 `blocked_reason`을 전하고 멈춥니다.
3. 확인받은 뒤 `trip_cancel`에 `record_id`와 사유(말했을 때만)를 넣어 한 번만 부릅니다.
4. 취소 요청의 결과는 나중에 `trip_cancel_status`로 봅니다. `cancel_status`가 대기면 관리자 확인 중, 승인이면 취소됨, 반려면 출장은 그대로이고 `cancel_reject_reason`이 반려 사유입니다.

## 지출·구매
- 지출은 `expense_request`에 금액, 지출일, 분류(식대·교통비·소모품·기타), 사유를 넣습니다.
- 구매는 `purchase_request`에 요청명, 수량, 예상금액, 필요일, 사유를 넣습니다.
  품목·거래처는 `record_query`로 `inventory`·`clients`에서 id를 찾아 `item_id`·`vendor_id`로 넣습니다.
- 사용자가 말하지 않은 금액이나 수량은 만들지 않고 묻습니다.

신청 뒤에는 `approval_pending`으로 본인 대기 건을 보여 줄 수 있습니다.
