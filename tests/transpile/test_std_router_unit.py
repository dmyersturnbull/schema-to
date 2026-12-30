"""Unit tests for the target names accepted by [schema_to.transpile.std_router][]."""

import pytest

from schema_to.transpile.std_router import SupportedTarget


@pytest.mark.parametrize("target", SupportedTarget)
def test_target_accepts_any_case_and_either_separator(target: SupportedTarget) -> None:
    for spelling in (target.value, target.name):
        assert SupportedTarget(spelling) is target
        assert SupportedTarget(spelling.lower()) is target
        assert SupportedTarget(spelling.upper()) is target
        assert SupportedTarget(spelling.title()) is target


@pytest.mark.parametrize("spelling", ["typescript", "jsonschema", "json schema", ""])
def test_unknown_target_is_rejected_with_the_options(spelling: str) -> None:
    with pytest.raises(ValueError, match="is not one of 'fastapi', 'json-schema'"):
        SupportedTarget(spelling)


def test_non_string_target_is_a_type_error() -> None:
    with pytest.raises(TypeError):
        SupportedTarget(3)
