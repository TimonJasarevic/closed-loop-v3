"""The recorder writes each topic's messages and the run's metadata."""

import json
from datetime import UTC, datetime
from pathlib import Path

from odt_common.config import AppConfig
from recorder.core import Recorder

REPO = Path(__file__).resolve().parents[3]
FIXTURES = REPO / "libs/common/tests/fixtures"


def test_records_messages_and_metadata(tmp_path):
    config = AppConfig.load(REPO / "config/closed-loop.yaml")
    r = Recorder(tmp_path / "run-1", config, "A", REPO)
    now = datetime(2026, 12, 1, 10, tzinfo=UTC)
    state = json.loads((FIXTURES / "dc.state.json").read_text())
    r.on_message("state", state, now)
    r.on_message("state", state, now)
    r.on_message("workload", {"message_type": "heartbeat", "timestamp": now.isoformat()}, now)
    r.close()
    lines = (tmp_path / "run-1/dc.state.jsonl").read_text().splitlines()
    assert [json.loads(line) for line in lines] == [state, state]
    meta = json.loads((tmp_path / "run-1/metadata.json").read_text())
    assert meta["policy"] == "twin" and meta["scenario"] == "A" and meta["seed"] == 42
    assert meta["messages"] == {"dc.state": 2, "dc.workload": 1}
    assert meta["config"]["closed_loop"]["slots_per_worker"] == 4
