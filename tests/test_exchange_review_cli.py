import hashlib
import json

import pytest

from har2load.application import Application
from har2load.cli import main


def _call(capsys, *args, status=0):
    assert main(list(map(str, args))) == status
    return json.loads(capsys.readouterr().out)


@pytest.fixture
def inputs(tmp_path):
    raw, plan, selected, ws, bundle = [tmp_path / k for k in ("raw", "plan", "sel", "ws", "gen")]
    entries = [{"request": {"method": "GET", "url": "https://example.invalid/same?k=HIDDEN",
                            "headers": [{"name": "X-Example", "value": "VERY_PRIVATE"}]},
                "response": {"status": 200}} for _ in range(3)]
    raw.write_text(json.dumps({"log": {"entries": entries}}))
    plan.write_text(json.dumps({"schema_version": "1.0", "index_base": 0,
        "source_sha256": hashlib.sha256(raw.read_bytes()).hexdigest(),
        "decisions": [{"start": 0, "end": 0, "action": "exclude", "reason": "manual"},
                      {"start": 1, "end": 2, "action": "keep", "reason": "business"}]}))
    return raw, plan, selected, ws, bundle


def test_select_import_generate_review_pinned_pages_and_provenance(capsys, inputs):
    raw, plan, selected, ws, bundle = inputs
    args = ("select", "har", raw, "--plan", plan)
    _call(capsys, *args, "--check")
    assert not selected.exists()
    _call(capsys, *args, "--output", selected)
    _call(capsys, "import", selected / "selected.har", "--workspace", ws)
    _call(capsys, "generate", "--workspace", ws, "--target", "jmeter", "--output", bundle)
    review = ("review", "exchanges", "--workspace", ws, "--bundle", bundle, "--limit", 1)
    first = _call(capsys, *review, "--source", raw, "--selection", selected)
    assert "VERY_PRIVATE" not in str(first) and "HIDDEN" not in str(first)
    assert first["data"]["source_sha256"] == hashlib.sha256(raw.read_bytes()).hexdigest()
    assert first["data"]["total"] == 2 and len(first["data"]["rows"]) == 1
    pin = first["continuation"]["review_pin"]
    second = _call(capsys, *review, "--source", raw, "--selection", selected,
                   "--offset", 1, "--review-pin", pin)
    assert second["continuation"] is None
    assert [first["data"]["rows"][0]["source_index"], second["data"]["rows"][0]["source_index"]
            ] == [1, 2]
    assert _call(capsys, *review, "--offset", 1, "--review-pin", pin,
                 status=3)["diagnostics"][0]["code"] == "REVIEW_PIN_MISMATCH"
    assert _call(capsys, *review, "--offset", 1, status=2)["data"] == {}
    raw.write_bytes(raw.read_bytes() + b"\n")
    _call(capsys, *review, "--source", raw, "--selection", selected, status=3)


def test_review_integrity_and_legacy_refusal(capsys, inputs):
    raw, _, _, ws, bundle = inputs
    app = Application()
    app.import_capture(raw, ws)
    app.generate(ws, output=bundle, host_layout="literal", targets=("jmeter",))
    args = ("review", "exchanges", "--workspace", ws, "--bundle", bundle)
    assert _call(capsys, *args, status=3)["diagnostics"][0]["code"] == "REVIEW_LAYOUT_UNSUPPORTED"
    with (bundle / "jmeter/scenario.jmx").open("ab") as f:
        f.write(b" ")
    assert _call(capsys, *args, status=3)["diagnostics"][0]["code"] == "REVIEW_DIGEST_MISMATCH"
