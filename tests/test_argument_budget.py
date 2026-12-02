"""A large but valid Parameters table must not strand the generated bundle."""

import json
import xml.etree.ElementTree as ET

from har2load.application import Application
from har2load.composition import compose_jmeter


def test_generated_dense_parameter_tables_remain_composable(tmp_path):
    pair_string = "&".join(["p=1"] * 128)
    entries = [{"request": {"method": "GET", "url": f"https://example.invalid/{i}?{pair_string}"},
                "response": {"status": 200}} for i in range(170)]
    app = Application()
    bundles = []
    for label, rows in (("TF_Large", entries), ("TF_Small", entries[:1])):
        source, ws, bundle = (tmp_path / (label + s) for s in (".har", "-ws", "-gen"))
        source.write_text(json.dumps({"log": {"entries": rows}}))
        app.import_capture(source, ws)
        assert app.generate(ws, targets=("jmeter",), output=bundle)["status"] == "ok"
        bundles.append((label, bundle))
    tree = ET.parse(bundles[0][1] / "jmeter/scenario.jmx")
    assert len(list(tree.iter())) <= 128_000
    report = json.loads((bundles[0][1] / "report.json").read_bytes())
    assert {row["argument_representation"] for row in report["source_map"]
            if row["kind"] == "request"} == {"editable", "raw_node_limit"}
    assert compose_jmeter(bundles, None)["data"]["write_performed"] is False
