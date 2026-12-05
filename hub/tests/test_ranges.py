import pytest

from model_hub.ranges import ByteRange, RangeNotSatisfiableError, parse_range

SIZE = 1000


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, None),
        ("bytes=0-99", (0, 99)),
        ("bytes=500-", (500, 999)),
        ("bytes=900-5000", (900, 999)),
        ("bytes=-100", (900, 999)),
        ("bytes=-5000", (0, 999)),
        (" bytes=10-20 ", (10, 20)),
        # Ignored (whole file): unsupported or malformed.
        ("bytes=0-1,5-6", None),
        ("items=0-10", None),
        ("bytes=abc", None),
        ("bytes=-", None),
        ("bytes=20-10", None),
    ],
)
def test_parse_range(header: str | None, expected: tuple[int, int] | None) -> None:
    assert parse_range(header, SIZE) == expected


@pytest.mark.parametrize(
    ("header", "size"),
    [("bytes=1000-", SIZE), ("bytes=5000-6000", SIZE), ("bytes=-0", SIZE), ("bytes=-10", 0)],
)
def test_unsatisfiable(header: str, size: int) -> None:
    with pytest.raises(RangeNotSatisfiableError):
        parse_range(header, size)


def test_byte_range_helpers() -> None:
    whole = ByteRange.whole(1000)
    assert whole == ByteRange(0, 999)
    assert whole.length == 1000
    assert ByteRange(10, 19).length == 10
    assert ByteRange(10, 19).content_range(1000) == "bytes 10-19/1000"
