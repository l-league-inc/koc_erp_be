"""워크봇 실행 결과를 화면에 그릴 구조로 다듬습니다.

결과는 `{summary, columns, items, needs_review, follow_ups}`입니다.
- columns: 표의 열 `[{key, label}]`
- items: 표의 행. 키는 columns의 key이고, 레코드에서 온 행은 `record_id`가 있습니다.
- needs_review: 사람이 보고 판단해야 하는지. 확인 대기 실행은 언제나 true로 내보냅니다.
- follow_ups: 버튼 하나로 이어서 할 레코드 만들기 제안
"""

import json
from decimal import Decimal
from typing import Any

from assistant.models import WorkbotRun

MAX_COLUMNS = 12
MAX_ITEMS = 100
MAX_FOLLOW_UPS = 5
_MAX_TEXT = 500
_MAX_KEY = 50

Cell = str | int | float | bool | None


def cell(value: Any) -> Cell:
    """표 칸에 넣을 값으로 바꿉니다. 선택·사람·날짜 같은 객체는 읽을 수 있는 글자로 줄입니다."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, str):
        return value[:_MAX_TEXT]
    if isinstance(value, list):
        parts = [str(cell(item)) for item in value if cell(item) not in (None, "")]
        return ", ".join(parts)[:_MAX_TEXT]
    if isinstance(value, dict):
        for key in ("name", "title", "label", "email"):
            if value.get(key):
                return cell(value[key])
        if value.get("start"):
            end = value.get("end")
            return f"{value['start']} ~ {end}" if end else str(value["start"])
        return json.dumps(value, ensure_ascii=False, default=str)[:_MAX_TEXT]
    return str(value)[:_MAX_TEXT]


def flag(value: Any) -> bool:
    """모델이 "false" 같은 글자로 답해도 참·거짓을 바르게 읽습니다."""
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes", "y"}
    return value is True or (isinstance(value, int) and value == 1)


def clean_columns(raw: Any) -> list[dict[str, str]]:
    columns: list[dict[str, str]] = []
    seen: set[str] = set()
    if not isinstance(raw, list):
        return columns
    for item in raw:
        if isinstance(item, dict):
            key = str(item.get("key") or "").strip()
            label = str(item.get("label") or key).strip()
        elif isinstance(item, str):
            key = label = item.strip()
        else:
            continue
        if not key or key in seen or key == "record_id":
            continue
        seen.add(key)
        columns.append({"key": key[:_MAX_KEY], "label": label[:_MAX_KEY]})
        if len(columns) >= MAX_COLUMNS:
            break
    return columns


def _record_id(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def clean_items(raw: Any) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return items
    for row in raw[:MAX_ITEMS]:
        if not isinstance(row, dict):
            continue
        item: dict[str, Any] = {
            str(key)[:_MAX_KEY]: cell(value) for key, value in row.items() if key != "record_id"
        }
        record_id = _record_id(row.get("record_id"))
        if record_id is not None:
            item["record_id"] = record_id
        items.append(item)
    return items


def build_result(
    summary: str,
    *,
    columns: Any = None,
    items: Any = None,
    needs_review: bool = False,
    follow_ups: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    cleaned_items = clean_items(items)
    cleaned_columns = clean_columns(columns)
    if cleaned_items and not cleaned_columns:
        keys: list[str] = []
        for item in cleaned_items:
            keys.extend(key for key in item if key != "record_id" and key not in keys)
        cleaned_columns = [{"key": key, "label": key} for key in keys[:MAX_COLUMNS]]
    return {
        "summary": (summary or "")[:1000],
        "columns": cleaned_columns,
        "items": cleaned_items,
        "needs_review": bool(needs_review),
        "follow_ups": list(follow_ups or [])[:MAX_FOLLOW_UPS],
    }


def serialize_result(run: WorkbotRun) -> dict[str, Any]:
    """저장된 결과를 응답 모양으로 맞춥니다. 결과가 없던 예전 실행은 summary만 채웁니다."""
    stored = run.result if isinstance(run.result, dict) else {}
    summary = str(stored.get("summary") or "")
    if not summary and run.status in {WorkbotRun.Status.SUCCESS, WorkbotRun.Status.WAITING}:
        summary = run.summary
    return {
        "summary": summary,
        "columns": stored.get("columns") or [],
        "items": stored.get("items") or [],
        "needs_review": run.status == WorkbotRun.Status.WAITING or bool(stored.get("needs_review")),
        "follow_ups": stored.get("follow_ups") or [],
    }
