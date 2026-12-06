import pytest

from har2load.domain import Har2LoadError
from har2load.json_token_spans import json_token_spans
from har2load.values import MAX_JSON_DEPTH, MAX_TEXT_BYTES


def test_offsets_are_character_offsets_for_source_order_whole_tokens() -> None:
    text = ' \r\n{"雪":0, "a\\u002fb~": ["x\\"}]", -0.10E+02], "": {"01":true}} \t'
    spans = json_token_spans(text, ["//01", "/a~1b~0/1", "/a~1b~0/0"])
    assert [(s.pointer, text[s.start:s.end]) for s in spans] == [
        ("/a~1b~0/0", '"x\\"}]"'), ("/a~1b~0/1", "-0.10E+02"), ("//01", "true")]


def test_long_integer_is_not_converted_to_int_during_offset_scan() -> None:
    text = '{"skip":[{"large":' + "9" * 5000 + '}], "pick":null}'
    span, = json_token_spans(text, ["/pick"])
    assert text[span.start:span.end] == "null"


@pytest.mark.parametrize("text, pointers", [
    ('{"target":0, "ignore":{"a":1,"\\u0061":2}}', ["/target"]),
    ('{"target":0, "ignore":"\\uD800"}', ["/target"]),
    ('{"target":0, "ignore":NaN}', ["/target"]),
    ('{"target":0} trailing', ["/target"]),
    ('{"target":[0]}', ["/target", "/target/0"]),
    ('{"target":[0]}', ["/target/00"]),
    ('{"target":[0]}', ["/target/-"]),
    ('{"target":[0]}', ["/target/1"]),
    ('{"bad~key":0}', ["/bad~key"]),
    ('{"target":0}', ["/target", "/target"]),
    ("[" * (MAX_JSON_DEPTH + 1) + "]" * (MAX_JSON_DEPTH + 1), []),
    ('"' + "é" * (MAX_TEXT_BYTES // 2) + '"', []),
])
def test_invalid_document_or_addresses_fail_closed(text: str, pointers: list[str]) -> None:
    with pytest.raises(Har2LoadError):
        json_token_spans(text, pointers)
