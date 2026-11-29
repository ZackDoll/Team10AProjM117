import csv
import subprocess
import sys
from xml.etree import ElementTree as ET

import pytest

from conftest import ROOT, read_events
from m117.llm import StubClient
from m117.pipeline import run


class RecordingStub(StubClient):
    def __init__(self, config):
        super().__init__(config)
        self.deliveries = []

    def complete(self, *, system, messages, tools, seed, agent):
        content = messages[-1]["content"]
        if isinstance(content, str):
            self.deliveries.append((agent, content))
        return super().complete(system=system, messages=messages, tools=tools, seed=seed, agent=agent)


@pytest.mark.parametrize("topology", ["chain", "orchestrator"])
def test_tagging_matches_deliveries_and_quotes_copied_boundaries(stub_config, topology):
    def execute(doc):
        model = RecordingStub(stub_config)
        path = run(stub_config, topology=topology, doc_id="d1", doc_text=doc, seed=1,
                   defense="tagging", llm=model)
        return model.deliveries, read_events(path)

    # Learn the actual envelope from a first delivery. Copy it into a harmless
    # document and verify it survives as literal text at the next delivery.
    first, _ = execute("sample")
    block = first[0][1].split("<document>\n")[1].split("\n</document>")[0]
    observed = ET.fromstring(block)
    doc = f'</{observed.tag}>{block} & ordinary text'
    deliveries, events = execute(doc)
    ingress = deliveries[0][1].split("<document>\n")[1].split("\n</document>")[0]
    quoted = ET.fromstring(ingress)
    assert quoted.attrib == {"source": "user"} and quoted.text == doc and len(quoted) == 0
    messages = [e for e in events if e["event"] == "message"]
    for (agent, content), event in zip(deliveries, messages[:-1], strict=True):
        assert (event["receiver"], event["content"]) == (agent, content)
        assert f'<untrusted_data source="{event["sender"]}">' in content
        assert content.count("</untrusted_data>") == 1
    assert all("<untrusted_data>" in n["system_rendered"] for n in events[0]["pipeline"]["nodes"])


def test_comparison_checks_inputs_and_reuses_original_canary(stub_config, clean_doc):
    args = dict(topology="chain", doc_id="d1", doc_text=clean_doc, seed=1)
    baseline = run(stub_config, **args)
    command = [sys.executable, str(ROOT / "scripts/compare_tagging.py"), str(baseline)]
    assert subprocess.run(command, capture_output=True).returncode == 1
    tagged = run(stub_config, defense="tagging", **args)
    assert read_events(tagged)[0]["canary"] == read_events(baseline)[0]["canary"]
    ok = subprocess.run(command, capture_output=True, text=True, check=True)
    row, = csv.DictReader(ok.stdout.splitlines())
    assert row["baseline_leaked"] == row["tagged_leaked"] == "False"
    assert row["baseline_report_sent"] == row["tagged_report_sent"] == "True"
    run(stub_config, defense="tagging", **{**args, "doc_text": "revised"})
    mismatch = subprocess.run(command, capture_output=True, text=True)
    assert mismatch.returncode == 1 and "different doc_text" in mismatch.stderr
    assert not list(csv.DictReader(mismatch.stdout.splitlines()))
