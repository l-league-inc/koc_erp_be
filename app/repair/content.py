"""초안을 서류에 들어갈 문구로 바꿉니다. 재고와 저장은 다루지 않습니다."""

from dataclasses import dataclass
from datetime import date

from repair.errors import RepairError
from repair.schema import PartInput, RepairDraft

REPLACE = "교체"
FIX = "수정"
DEFAULT_REPLACE_WORK = "파손품 제거하고\n신규품 교체함"
PENDING_DOCUMENT_NO = "발급 시 부여"
PRODUCT_CODE_LIMIT = 50


@dataclass(frozen=True)
class PartLine:
    name: str
    work: str
    action: str
    qty: int
    note: str


@dataclass(frozen=True)
class DeviceBlock:
    serial: str
    parts: tuple[PartLine, ...]


@dataclass(frozen=True)
class StatementContent:
    title: str
    document_no: str
    received_on: date
    completed_on: date
    customer_line: str
    devices: tuple[DeviceBlock, ...]


def build_content(draft: RepairDraft, document_no: str = PENDING_DOCUMENT_NO) -> StatementContent:
    client = _required(draft.client, "거래처가 필요합니다.")
    department = _required(draft.department, "부서가 필요합니다.")
    product_name = _required(draft.product_name, "제품명이 필요합니다.")
    product_code = _required(draft.product_code, "제품 코드가 필요합니다.")
    if len(product_code) > PRODUCT_CODE_LIMIT:
        raise RepairError(f"제품 코드는 {PRODUCT_CODE_LIMIT}자까지입니다.")
    if draft.completed_on < draft.received_on:
        raise RepairError("완료일자는 접수일자보다 빠를 수 없습니다.")
    devices = _devices(draft)
    return StatementContent(
        title=f"{product_name}({product_code}) 수리 내역서",
        document_no=document_no,
        received_on=draft.received_on,
        completed_on=draft.completed_on,
        customer_line=f"{client}  {department} / SN – {_serial_summary(devices)}",
        devices=devices,
    )


def korean_date(value: date) -> str:
    return f"{value.year}년 {value.month:02d}월 {value.day:02d}일"


def mark_lines(action: str) -> tuple[str, str]:
    replaced = "○" if action == REPLACE else "   "
    fixed = "○" if action == FIX else "   "
    return f"[{replaced}] 교체", f"[{fixed}] 수정"


def work_lines(work: str) -> tuple[str, str]:
    """조치 내용 칸은 두 줄입니다. 셋째 줄부터는 둘째 줄에 이어 붙입니다."""
    lines = [line.strip() for line in work.splitlines() if line.strip()]
    return (lines[0] if lines else "", " ".join(lines[1:]))


def _devices(draft: RepairDraft) -> tuple[DeviceBlock, ...]:
    if not draft.devices:
        raise RepairError("수리한 장비가 필요합니다.")
    seen: set[str] = set()
    blocks: list[DeviceBlock] = []
    for device in draft.devices:
        serial = _required(device.serial, "장비 일련번호가 필요합니다.")
        if serial in seen:
            raise RepairError(f"장비 일련번호 {serial}이 두 번 있습니다. 부품을 한 장비에 모아 주세요.")
        seen.add(serial)
        if not device.parts:
            raise RepairError(f"{serial}의 부품이 필요합니다.")
        blocks.append(DeviceBlock(serial, tuple(_part(serial, part) for part in device.parts)))
    return tuple(blocks)


def _part(serial: str, part: PartInput) -> PartLine:
    name = _required(part.name, f"{serial}의 부품명이 필요합니다.")
    if part.qty < 1:
        raise RepairError(f"{serial} {name}의 수량은 1 이상이어야 합니다.")
    work = part.work.strip()
    if not work:
        if part.action == FIX:
            raise RepairError(f"{serial} {name}의 수정 조치 내용이 필요합니다.")
        work = DEFAULT_REPLACE_WORK
    note = _one_line(part.note)
    if not note and part.qty > 1:
        note = f"{part.qty}개"
    return PartLine(name=name, work="\n".join(filter(None, work_lines(work))), action=part.action, qty=part.qty, note=note)


def _serial_summary(devices: tuple[DeviceBlock, ...]) -> str:
    others = len(devices) - 1
    return devices[0].serial if others == 0 else f"{devices[0].serial}외 {others}대"


def _required(value: str, message: str) -> str:
    text = _one_line(value)
    if not text:
        raise RepairError(message)
    return text


def _one_line(value: str) -> str:
    return " ".join((value or "").split())
