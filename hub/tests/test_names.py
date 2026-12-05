import pytest

from model_hub.names import (
    InvalidNameError,
    ModelVersion,
    is_hidden,
    validate_file_path,
    validate_name,
)


@pytest.mark.parametrize("value", ["bart-large-mnli", "v1", "v1.2.3", "A_b-9"])
def test_valid_names(value: str) -> None:
    assert validate_name(value, "version") == value


@pytest.mark.parametrize("value", ["", ".hidden", "..", "a..b", "a/b", "a\\b", "x" * 101, "a b"])
def test_invalid_names(value: str) -> None:
    with pytest.raises(InvalidNameError, match="invalid version"):
        validate_name(value, "version")


@pytest.mark.parametrize("value", ["config.json", "tokenizer/vocab.txt", "a/b/c.safetensors"])
def test_valid_file_paths(value: str) -> None:
    assert validate_file_path(value) == value


@pytest.mark.parametrize(
    "value",
    ["", "/etc/passwd", "../secret", "a/../b", "./a", "a//b", "a/", ".env", "a/.git/x", "a\\b"],
)
def test_invalid_file_paths(value: str) -> None:
    with pytest.raises(InvalidNameError):
        validate_file_path(value)


def test_model_version_is_validated_and_printable() -> None:
    assert str(ModelVersion("bart-large-mnli", "v1")) == "bart-large-mnli/v1"
    with pytest.raises(InvalidNameError, match="invalid model name"):
        ModelVersion("../x", "v1")
    with pytest.raises(InvalidNameError, match="invalid version"):
        ModelVersion("demo-model", "..")


@pytest.mark.parametrize(
    ("name", "hidden"), [(".cache", True), (".tmp-v1-ab", True), ("v1", False)]
)
def test_is_hidden(name: str, hidden: bool) -> None:
    assert is_hidden(name) is hidden
