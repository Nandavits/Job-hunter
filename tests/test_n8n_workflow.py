import json
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WF = json.loads((ROOT / "n8n" / "job-hunter-monitor.json").read_text(encoding="utf-8"))


def test_workflow_is_a_chain_of_known_nodes():
    names = [n["name"] for n in WF["nodes"]]
    assert len(set(names)) == len(names)
    for src, conn in WF["connections"].items():
        assert src in names and all(t["node"] in names for t in conn["main"][0])
    types = {n["type"] for n in WF["nodes"]}
    assert types == {"n8n-nodes-base.scheduleTrigger", "n8n-nodes-base.code", "n8n-nodes-base.emailSend"}
    assert "YOUR_GMAIL_ADDRESS" in json.dumps(WF)                 # filled in by n8n-setup.bat, never committed


@pytest.mark.skipif(subprocess.run(["which", "node"], capture_output=True).returncode != 0, reason="no node")
def test_code_steps_are_valid_javascript(tmp_path):
    for n in WF["nodes"]:
        if n["type"] == "n8n-nodes-base.code":
            f = tmp_path / "step.js"
            f.write_text("(async function(){\n" + n["parameters"]["jsCode"] + "\n})", encoding="utf-8")
            assert subprocess.run(["node", "--check", str(f)], capture_output=True).returncode == 0, n["name"]


def test_n8n_only_starts_when_asked_and_reads_data_read_only():
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    n8n = compose["services"]["n8n"]
    assert n8n["profiles"] == ["n8n"]
    assert "./data:/jobhunter-data:ro" in n8n["volumes"]
    assert all(p.startswith("127.0.0.1:") for p in n8n["ports"])


def test_error_alert_workflow():
    wf = json.loads((ROOT / "n8n" / "job-hunter-error-alert.json").read_text(encoding="utf-8"))
    assert [n["type"] for n in wf["nodes"]] == ["n8n-nodes-base.errorTrigger", "n8n-nodes-base.emailSend"]
    assert "YOUR_GMAIL_ADDRESS" in json.dumps(wf)
