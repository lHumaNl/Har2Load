import hashlib
import json
import runpy
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "skills/har2load/scripts/jtl_summary.py"


def test_quoted_fields_multiline_first_failed_sample_and_value_free_output(tmp_path):
    p = tmp_path / "input with spaces.jtl"
    p.write_bytes(('\ufeffresponseCode,success,label,responseMessage\r\n'
                   '200,true,ok,"two,\r\nlines"\r\n'
                   '200,false,"secret, label",PRIVATE\r\n'
                   'Non HTTP response code: PRIVATE,false,other,msg\r\n').encode())
    r = subprocess.run([sys.executable, "-I", _SCRIPT, p], capture_output=True, check=True)
    assert b"secret" not in r.stdout and b"PRIVATE" not in r.stdout
    assert json.loads(r.stdout) == {"status": "ok", "total": 3, "failed": 2,
        "response_codes": {"200": 2, "other": 1}, "first_failure": {"record": 2,
        "response_code": "200", "label_sha256": hashlib.sha256(b"secret, label").hexdigest()}}


@pytest.mark.parametrize("data", ["<xml/>", 'success,responseCode,label\nfalse,500,"bad',
                                  "label,success,responseCode\nsample,unknown,200",
                                  "success,responseCode,label\ntrue,200," + "," * 150000])
def test_invalid_or_oversized_is_not_success(tmp_path, data):
    p = tmp_path / "bad.jtl"
    p.write_text(data)
    r = subprocess.run([sys.executable, "-I", _SCRIPT, p], capture_output=True)
    assert r.returncode == 2 and json.loads(r.stdout)["status"] == "error"


def test_appended_complete_records_cannot_bypass_initial_byte_check(tmp_path, monkeypatch):
    p = tmp_path / "growing.jtl"
    initial = b"responseCode,success,label\r\n200,true,first\r\n"
    p.write_bytes(initial + b"200,true,added\r\n")
    main = runpy.run_path(str(_SCRIPT))["main"]
    monkeypatch.setitem(main.__globals__, "_FILE_LIMIT", len(initial))
    actual = p.stat()
    monkeypatch.setattr(Path, "stat", lambda self: SimpleNamespace(
        st_mode=actual.st_mode, st_size=len(initial)))
    assert main([str(p)]) == 2
