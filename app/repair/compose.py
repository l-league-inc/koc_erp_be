"""자연어 지시나 모델 인자를 수리내역서 초안으로 바꿉니다."""

from typing import Any

from django.utils import timezone
from pydantic import ValidationError

from assistant import llm
from repair.content import FIX, REPLACE, build_content
from repair.errors import RepairError
from repair.schema import RepairDraft

_REQUIRED = {
    "client": "거래처가 필요합니다.",
    "department": "부서가 필요합니다.",
    "received_on": "접수일자가 필요합니다.",
    "completed_on": "완료일자가 필요합니다.",
}
_OPTIONAL = ("product_name", "product_code")


def draft_from_instruction(user, instruction: str, model: str = "") -> RepairDraft:
    text = (instruction or "").strip()
    if not text:
        raise RepairError("지시가 필요합니다.")
    chosen = llm.use_model(user, model)
    parsed = llm.complete_json(
        [
            {
                "role": "system",
                "content": (
                    "당신은 KOC 수리내역서 작성자입니다. JSON으로만 답합니다. "
                    f"오늘은 {timezone.now().date().isoformat()}입니다. 연도를 말하지 않은 날짜는 오늘과 가장 가까운 지난 날짜입니다. "
                    "사용자가 말하지 않은 거래처, 부서, 날짜, 일련번호, 부품, 조치 내용을 만들지 않습니다. 말하지 않은 값은 null입니다. "
                    "문서번호와 재고 수량은 넣지 않습니다. "
                    "키는 client, department, product_name, product_code, received_on, completed_on, devices입니다. "
                    "received_on은 접수일, completed_on은 수리 완료일이고 YYYY-MM-DD입니다. "
                    "devices 항목은 serial과 parts이고, parts 항목은 name, action, work, qty, note입니다. "
                    "serial에는 일련번호만 넣습니다. name은 사용자가 말한 부품명 그대로입니다. "
                    "action은 새 부품으로 바꿨으면 교체, 고쳐서 다시 썼으면 수정입니다. 어느 쪽인지 말하지 않았으면 null입니다. "
                    "work는 조치 내용을 따로 말했을 때만 넣습니다. qty를 말하지 않았으면 1입니다."
                ),
            },
            {"role": "user", "content": text},
        ],
        model=chosen,
    )
    return draft_from_payload(parsed)


def draft_from_payload(payload: Any) -> RepairDraft:
    """필요한 값을 확인한 초안입니다. 빠진 값은 추측하지 않고 무엇이 없는지 알립니다."""
    if not isinstance(payload, dict):
        raise RepairError("수리내역서 항목을 해석하지 못했습니다.")
    values: dict[str, Any] = {}
    for key, message in _REQUIRED.items():
        values[key] = _text(payload.get(key))
        if not values[key]:
            raise RepairError(message)
    for key in _OPTIONAL:
        if text := _text(payload.get(key)):
            values[key] = text
    devices = payload.get("devices")
    if not isinstance(devices, list) or not devices:
        raise RepairError("수리한 장비가 필요합니다.")
    values["devices"] = [_device(item) for item in devices]
    try:
        draft = RepairDraft.model_validate(values)
    except ValidationError:
        raise RepairError("날짜는 YYYY-MM-DD, 수량은 1 이상의 정수여야 합니다.") from None
    build_content(draft)
    return draft


def _device(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise RepairError("장비 항목을 해석하지 못했습니다.")
    parts = item.get("parts")
    serial = _text(item.get("serial"))
    if not serial:
        raise RepairError("장비 일련번호가 필요합니다.")
    if not isinstance(parts, list) or not parts:
        raise RepairError(f"{serial}의 부품이 필요합니다.")
    return {"serial": serial, "parts": [_part(serial, part) for part in parts]}


def _part(serial: str, item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise RepairError("부품 항목을 해석하지 못했습니다.")
    name = _text(item.get("name"))
    action = _text(item.get("action"))
    if not name:
        raise RepairError(f"{serial}의 부품명이 필요합니다.")
    if action not in {REPLACE, FIX}:
        # 교체는 재고를 빼므로 짐작하지 않습니다.
        raise RepairError(f"{serial} {name}이 교체인지 수정인지 필요합니다.")
    qty = item.get("qty")
    return {
        "name": name,
        "action": action,
        "work": str(item.get("work") or "").strip(),
        "qty": 1 if qty in (None, "") else qty,
        "note": _text(item.get("note")),
        "item_id": item.get("item_id") or None,
    }


def _text(value: Any) -> str:
    text = " ".join(str(value if value is not None else "").split())
    return "" if text.lower() == "null" else text
