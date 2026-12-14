from repair.schema import DeviceInput, PartInput, RepairDraft

EXAMPLE_NO = "ESLP440P AS-2026-09-003"
EXAMPLE_PARTS = (
    ("LP21010168", ("베터리", "전면판넬")),
    ("LP220122", ("베터리", "인버터")),
    ("LP21010172", ("AC콘센트",)),
    ("LP21010179", ("AC콘센트",)),
    ("LP21010180", ("전면판넬",)),
    ("LP23401101", ("전면판넬",)),
    ("LP2201228", ("전면판넬", "베터리")),
    ("LP21010169", ("AC콘센트",)),
    ("LP21010176", ("AC콘센트",)),
)


def example_draft(**changes) -> RepairDraft:
    values = {
        "client": "LG유플러스",
        "department": "인천운영팀",
        "received_on": "2026-09-01",
        "completed_on": "2026-09-18",
        "devices": [
            DeviceInput(serial=serial, parts=[PartInput(name=name) for name in names])
            for serial, names in EXAMPLE_PARTS
        ],
    }
    return RepairDraft(**{**values, **changes})
