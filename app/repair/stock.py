"""교체 부품을 재고 품목에 연결하고 차감할 수량을 계산합니다."""

from collections import defaultdict
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Any

from repair.content import REPLACE
from repair.errors import RepairError
from repair.schema import RepairDraft
from workspace.models import PropertyValue, Record

INVENTORY_SLUG = "inventory"
QUANTITY_SLUG = "quantity"
# 서류에 적는 이름과 재고 품목명이 다른 부품입니다. 같은 이름의 품목이 있어도 이 표가 먼저입니다.
PART_ALIASES = {
    "배터리": "배터리팩(BMS포함)",
    "AC콘센트": "220V 콘센트",
}


class StockShortage(Exception):
    """재고가 부족해 발급을 멈췄습니다."""

    def __init__(self, lines: list["StockLine"]) -> None:
        self.lines = lines
        super().__init__(shortage_message(lines))


@dataclass(frozen=True)
class StockLine:
    item_id: int
    item_title: str
    required: Decimal
    current: Decimal | None  # 현재고 칸이 비어 있으면 None
    deducted: Decimal
    shortage: Decimal

    @property
    def remaining(self) -> Decimal | None:
        return None if self.current is None else self.current - self.deducted

    def as_dict(self) -> dict[str, Any]:
        return {
            key: float(value) if isinstance(value, Decimal) else value
            for key, value in {**asdict(self), "remaining": self.remaining}.items()
        }


@dataclass(frozen=True)
class UnmatchedPart:
    serial: str
    name: str


def resolve_items(workspace_id: int, draft: RepairDraft) -> tuple[RepairDraft, list[UnmatchedPart]]:
    """비어 있는 item_id를 부품명으로 채웁니다. 하나로 정해지지 않으면 채우지 않습니다."""
    titles = dict(_inventory(workspace_id).values_list("id", "title"))
    by_name: dict[str, list[int]] = defaultdict(list)
    for item_id, title in titles.items():
        by_name[_key(title)].append(item_id)
    resolved = draft.model_copy(deep=True)
    unmatched: list[UnmatchedPart] = []
    for device in resolved.devices:
        for part in device.parts:
            if part.action != REPLACE:
                part.item_id = None
                continue
            if part.item_id is not None:
                if part.item_id not in titles:
                    raise RepairError(f"{device.serial} {part.name}의 재고 품목을 찾을 수 없습니다.")
                continue
            matches = by_name.get(_target(part.name), [])
            if len(matches) == 1:
                part.item_id = matches[0]
            else:
                unmatched.append(UnmatchedPart(device.serial, part.name))
    return resolved, unmatched


def stock_lines(draft: RepairDraft, *, lock: bool = False) -> list[StockLine]:
    """품목별로 합산해 차감할 수량을 냅니다. 재고보다 많으면 0까지만 뺍니다."""
    required: dict[int, int] = defaultdict(int)
    for device in draft.devices:
        for part in device.parts:
            if part.action == REPLACE and part.item_id is not None:
                required[part.item_id] += part.qty
    titles = dict(Record.objects.filter(id__in=required).values_list("id", "title"))
    current = current_quantities(list(required), lock=lock)
    lines: list[StockLine] = []
    for item_id in sorted(required):
        needed = Decimal(required[item_id])
        held = current.get(item_id)
        deducted = min(needed, max(held or Decimal(0), Decimal(0)))
        lines.append(
            StockLine(item_id, titles.get(item_id, ""), needed, held, deducted, needed - deducted)
        )
    return lines


def current_quantities(item_ids: list[int], *, lock: bool = False) -> dict[int, Decimal]:
    """현재고입니다. 레코드 저장도 값 행을 먼저 쓰므로 잠글 때 값 행을 잠급니다."""
    values = PropertyValue.objects.filter(
        record_id__in=item_ids, property__slug=QUANTITY_SLUG, number_value__isnull=False
    ).order_by("record_id")
    if lock:
        values = values.select_for_update(of=("self",))
    return {value.record_id: value.number_value for value in values}


def shortage_message(lines: list[StockLine]) -> str:
    parts = [
        f"{line.item_title} 필요 {_plain(line.required)}, "
        + ("현재고 미입력" if line.current is None else f"현재고 {_plain(line.current)}")
        for line in lines
    ]
    return "재고가 부족합니다. " + " / ".join(parts)


def _inventory(workspace_id: int):
    return Record.objects.filter(
        database__workspace_id=workspace_id,
        database__slug=INVENTORY_SLUG,
        database__deleted_at__isnull=True,
    )


def _key(name: str) -> str:
    return "".join(name.split()).casefold().replace("베터리", "배터리")


_ALIAS_KEYS = {_key(name): _key(title) for name, title in PART_ALIASES.items()}


def _target(name: str) -> str:
    key = _key(name)
    return _ALIAS_KEYS.get(key, key)


def _plain(value: Decimal) -> str:
    return format(value.normalize(), "f")
