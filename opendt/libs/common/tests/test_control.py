"""Tests of the closed loop's message contract (models/control.py) and its configuration."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from odt_common.config import TOPICS, AppConfig
from odt_common.models.control import (
    Action,
    ClusterState,
    JobEvent,
    Recommendation,
    dump,
)

FIXTURES = Path(__file__).parent / "fixtures"
ROOT = Path(__file__).parents[3]
MODELS = {
    "dc.state": ClusterState,
    "dc.events": JobEvent,
    "ctl.recommendation": Recommendation,
    "ctl.action": Action,
}


def fixture(topic: str) -> dict:
    return json.loads((FIXTURES / f"{topic}.json").read_text())


@pytest.mark.parametrize("topic", MODELS)
def test_fixture_round_trips(topic):
    """Each example message parses, and dumps back to the same JSON."""
    message = MODELS[topic].model_validate(fixture(topic))
    again = dump(message)
    assert MODELS[topic].model_validate(again) == message
    assert again["schema"] == 1


@pytest.mark.parametrize("topic", MODELS)
def test_every_message_has_its_topic(topic):
    assert topic in {t["name"] for t in TOPICS.values()}


@pytest.mark.parametrize("topic", MODELS)
def test_unknown_field_is_rejected(topic):
    with pytest.raises(ValidationError):
        MODELS[topic].model_validate({**fixture(topic), "surprise": 1})


@pytest.mark.parametrize("topic", MODELS)
def test_other_schema_version_is_rejected(topic):
    with pytest.raises(ValidationError):
        MODELS[topic].model_validate({**fixture(topic), "schema": 2})


def test_supply_and_demand():
    """Supply counts only accepting workers; demand is running plus queued Jobs."""
    state = ClusterState.model_validate(
        {
            **fixture("dc.state"),
            "workers": [
                {"name": "cloud1", "accepting": True, "slots": 4, "busy": 4, "cpu_util": 0.9},
                {"name": "cloud2", "accepting": False, "slots": 4, "busy": 1, "cpu_util": 0.2},
            ],
        }
    )
    assert state.slots() == 4
    assert state.demand() == 2


@pytest.mark.parametrize(
    ("action", "to_workers"), [("scale_out", 4), ("scale_out", 6), ("scale_in", 4), ("hold", 5)]
)
def test_recommendation_moves_one_worker(action, to_workers):
    """From 4 workers: scale_out goes to 5 only, scale_in to 3 only, hold stays at 4."""
    with pytest.raises(ValidationError):
        Recommendation.model_validate(
            {**fixture("ctl.recommendation"), "action": action, "to_workers": to_workers}
        )


def test_hold_without_predictions():
    """Non-twin policies send no predictions."""
    rec = Recommendation.model_validate(
        {
            **fixture("ctl.recommendation"),
            "policy": "static",
            "action": "hold",
            "to_workers": 4,
            "predicted_p95_busy": {},
        }
    )
    assert rec.predicted_p95_busy == {}


def test_snapshot_not_after_decision():
    with pytest.raises(ValidationError):
        Recommendation.model_validate(
            {**fixture("ctl.recommendation"), "state_time": "2026-12-01T10:15:01Z"}
        )


def test_decision_latency():
    """Sample at 10:14:58, applied at 10:17:02 (after the 120 s boot delay): 124 s."""
    rec = Recommendation.model_validate(fixture("ctl.recommendation"))
    action = Action.model_validate(fixture("ctl.action"))
    assert (action.applied_at - rec.state_time).total_seconds() == 124


def test_rejected_action_is_not_applied():
    rejected = {**fixture("ctl.action"), "approved": False, "applied_at": None, "confirmed": False}
    assert not Action.model_validate(rejected).approved
    with pytest.raises(ValidationError):
        Action.model_validate({**rejected, "applied_at": fixture("ctl.action")["applied_at"]})


def test_confirmed_needs_applied():
    with pytest.raises(ValidationError):
        Action.model_validate({**fixture("ctl.action"), "applied_at": None})


def test_closed_loop_config_loads():
    """config/closed-loop.yaml passes the strict config, with the section 8 defaults."""
    loop = AppConfig.load(ROOT / "config" / "closed-loop.yaml").closed_loop
    assert loop is not None
    assert (loop.slots_per_worker, loop.slo_p95_busy, loop.decision_period_s) == (4, 0.80, 90)
    assert loop.starting_workers == {"twin": 4, "threshold": 4, "static": 5}
    assert loop.threshold.cooldown_s == 180


def test_default_config_has_no_closed_loop():
    assert AppConfig.load(ROOT / "config" / "default.yaml").closed_loop is None
