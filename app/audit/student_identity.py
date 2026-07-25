from __future__ import annotations

from typing import Any


def nested_dict(row: dict[str, Any], *keys: str) -> dict[str, Any]:
    value: Any = row
    for key in keys:
        if not isinstance(value, dict):
            return {}
        value = value.get(key)
    return value if isinstance(value, dict) else {}


def first_value(row: dict[str, Any], keys: tuple[str, ...]) -> str:
    sources = (
        row,
        nested_dict(row, "after"),
        nested_dict(row, "plan", "new"),
        nested_dict(row, "plan"),
        nested_dict(row, "before"),
    )
    for source in sources:
        for key in keys:
            value = str(source.get(key) or "").strip()
            if value:
                return value
    return ""


def student_number(row: dict[str, Any]) -> str:
    return first_value(row, ("extension_attribute3", "student_id"))


def campus_email(row: dict[str, Any]) -> str:
    return first_value(row, ("mail", "user_principal_name"))


def is_student_identity(row: dict[str, Any], *, student_only_run: bool = False) -> bool:
    user_type = first_value(row, ("user_type",)).lower()
    if user_type:
        return user_type == "student"
    extension_attribute1 = first_value(row, ("extension_attribute1",)).lower()
    if extension_attribute1:
        return extension_attribute1 == "student"
    return student_only_run
