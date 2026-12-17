"""Small, validated paragraph blueprints, independent of evidence and model calls."""
from __future__ import annotations

from copy import deepcopy

from .schemas import ParagraphTemplate


from litreader.profiles import default_profile


_TEMPLATES = default_profile()["templates"]


def validate_template(value: dict) -> dict:
    model = ParagraphTemplate.model_validate(value)
    if len(set(model.functions)) != len(model.functions):
        raise ValueError("TEMPLATE_INVALID: repeated function")
    if len(set(model.required_functions)) != len(model.required_functions):
        raise ValueError("TEMPLATE_INVALID: repeated required function")
    if not set(model.required_functions).issubset(model.functions):
        raise ValueError("TEMPLATE_INVALID: required functions must be allowed")
    return model.model_dump(mode="json")


BUILTIN_TEMPLATES = {value["id"]: validate_template(value) for value in _TEMPLATES}


def list_templates() -> list[dict]:
    return deepcopy(list(BUILTIN_TEMPLATES.values()))


def get_template(template_id: str, templates=None) -> dict:
    registry = BUILTIN_TEMPLATES if templates is None else {
        value["id"]: value for value in import_templates(templates)
    }
    if template_id not in registry:
        raise ValueError(f"TEMPLATE_UNKNOWN: {template_id}")
    return deepcopy(registry[template_id])


def import_templates(values: list[dict] | dict) -> list[dict]:
    """Validate an import without changing the process or project template registry."""
    if isinstance(values, dict):
        if set(values) == {"templates"}:
            values = values["templates"]
        else:
            if any(not isinstance(value, dict) or value.get("id") != key for key, value in values.items()):
                raise ValueError("TEMPLATE_INVALID: registry key must match template id")
            values = list(values.values())
    if not isinstance(values, list) or not values:
        raise ValueError("TEMPLATE_INVALID: a nonempty list is required")
    result = [validate_template(value) for value in values]
    if len({value["id"] for value in result}) != len(result):
        raise ValueError("TEMPLATE_INVALID: duplicate template ID")
    return result


validate_templates = import_templates
