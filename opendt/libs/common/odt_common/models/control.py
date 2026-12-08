"""The closed loop's messages: the contract between the sampler, the decision loop, the actuator and
the recorder (CLAUDE.md, section 7). A change here needs the team's agreement, an update of
CLAUDE.md and a line in docs/DECISIONS.md.

Topics (logical name -> topic, in config.TOPICS):
    state -> dc.state                    ClusterState     sampler -> decision, actuator, recorder
    events -> dc.events                  JobEvent         sampler -> decision, recorder
    recommendation -> ctl.recommendation Recommendation   decision -> actuator, recorder
    action -> ctl.action                 Action           actuator -> everyone

Job ids are the integer ids the sampler gives each Kubernetes Job (by its UID, in order of
creation), the same ids as the tasks it publishes on dc.workload.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from odt_common.models.task import UtcDatetime

SCHEMA = 1


class Message(BaseModel):
    """A message of the closed loop; an unknown field is an error, so the contract cannot drift."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    # `schema` on the wire; another name in Python, as BaseModel has a schema method
    schema_version: Literal[1] = Field(SCHEMA, alias="schema", description="Format version")


class Contract(BaseModel):
    """A part of a message, as strict as the message."""

    model_config = ConfigDict(extra="forbid")


# --- dc.state ---------------------------------------------------------------------------------


class WorkerState(Contract):
    """A Kubernetes worker: accepting new Jobs (uncordoned) or not, and its Job slots."""

    name: str = Field(..., description="Kubernetes node name, e.g. cloud1")
    accepting: bool = Field(..., description="True if schedulable (not cordoned)")
    slots: int = Field(..., description="One-CPU Job slots: cores - 1 (FNS C-1 rule)", ge=0)
    busy: int = Field(..., description="Slots taken: running Jobs and Jobs starting", ge=0)
    cpu_util: float = Field(..., description="Measured CPU utilization, 0 to 1", ge=0)


class QueuedJob(Contract):
    """A Job created but not running yet."""

    id: int = Field(..., description="The sampler's id of the Job")
    created: UtcDatetime = Field(..., description="Kubernetes creation time")


class RunningJob(Contract):
    """A Job running on a worker."""

    id: int = Field(..., description="The sampler's id of the Job")
    worker: str = Field(..., description="Node the Job runs on")
    elapsed_s: float = Field(..., description="Seconds since the Job started", ge=0)


class ClusterState(Message):
    """A snapshot of the FNS cluster, every 5 s, on dc.state."""

    time: UtcDatetime = Field(..., description="When the snapshot was taken")
    workers: list[WorkerState]
    queued_jobs: list[QueuedJob]
    running_jobs: list[RunningJob]

    def accepting_workers(self) -> list[WorkerState]:
        return [w for w in self.workers if w.accepting]

    def slots(self) -> int:
        """Slots on accepting workers: the supply s_t of the elasticity metrics."""
        return sum(w.slots for w in self.accepting_workers())

    def demand(self) -> int:
        """Running plus waiting Jobs: the demand d_t of the elasticity metrics."""
        return len(self.running_jobs) + len(self.queued_jobs)


# --- dc.events --------------------------------------------------------------------------------


class JobEvent(Message):
    """A Job appeared (job_created) or completed (job_completed), on dc.events. The completed
    Job's task record goes on dc.workload, under the same id."""

    time: UtcDatetime = Field(..., description="When the event happened in the cluster")
    event: Literal["job_created", "job_completed"]
    job_id: int


# --- ctl.recommendation -----------------------------------------------------------------------

Policy = Literal["twin", "threshold", "static"]
ScalingAction = Literal["scale_out", "scale_in", "hold"]
Candidate = Literal["keep", "add", "remove"]
STEP = {"scale_out": 1, "scale_in": -1, "hold": 0}


class StateCounts(Contract):
    """The counts the state check compares."""

    workers: int = Field(..., description="Accepting workers", ge=0)
    running: int = Field(..., ge=0)
    queued: int = Field(..., ge=0)


class StateCheck(Contract):
    """The twin's state against a fresh, read-only Kubernetes read, before a decision: the state
    accuracy metric. The decision is skipped unless `passed`."""

    age_s: float = Field(..., description="Age of the twin's state at the check", ge=0)
    twin: StateCounts
    actual: StateCounts
    passed: bool


class Recommendation(Message):
    """A decision of the decision loop, holds included, on ctl.recommendation: machine-readable,
    with a one-sentence `reason` for people."""

    id: str = Field(..., description="Unique id, e.g. rec-0042", min_length=1)
    time: UtcDatetime = Field(..., description="When the decision was made")
    state_time: UtcDatetime = Field(
        ...,
        description="Time of the dc.state snapshot the decision used; with ctl.action.applied_at "
        "it gives the decision latency (sample to applied action)",
    )
    policy: Policy
    action: ScalingAction
    from_workers: int = Field(..., description="Accepting workers when deciding", ge=0)
    to_workers: int = Field(..., description="Accepting workers after the action", ge=0)
    predicted_p95_busy: dict[Candidate, float] = Field(
        default_factory=dict,
        description="Per candidate, the predicted p95 busy fraction; empty for non-twin policies",
    )
    state_checked: bool = Field(..., description="True if the state check passed before deciding")
    state_check: StateCheck | None = Field(
        None, description="The check's counts; absent if no check ran (e.g. during warm-up)"
    )
    reason: str = Field(..., description="One sentence for people", min_length=1)

    @model_validator(mode="after")
    def one_worker_at_a_time(self) -> "Recommendation":
        """One worker more, one fewer, or the same (CLAUDE.md, rule P1)."""
        if self.to_workers - self.from_workers != STEP[self.action]:
            raise ValueError(
                f"{self.action} cannot go from {self.from_workers} to {self.to_workers} workers"
            )
        if self.state_time > self.time:
            raise ValueError("a decision cannot use a snapshot taken after it")
        return self


# --- ctl.action -------------------------------------------------------------------------------


class Action(Message):
    """What the actuator did with a recommendation, on ctl.action. A rejected (approved=false) or
    not yet applied action has no applied_at; a hold has no worker."""

    recommendation_id: str = Field(..., min_length=1)
    mode: Literal["manual", "auto"]
    approved: bool
    worker: str | None = Field(None, description="The worker cordoned or uncordoned")
    requested_at: UtcDatetime = Field(..., description="When the actuator received it")
    applied_at: UtcDatetime | None = Field(None, description="When the cordon change was made")
    confirmed: bool = Field(..., description="True once a later dc.state shows the change")

    @model_validator(mode="after")
    def consistent(self) -> "Action":
        if not self.approved and (self.applied_at is not None or self.confirmed):
            raise ValueError("a rejected action cannot be applied or confirmed")
        if self.confirmed and self.applied_at is None:
            raise ValueError("an action is confirmed only after it was applied")
        if self.applied_at is not None and self.applied_at < self.requested_at:
            raise ValueError("an action cannot be applied before it was requested")
        return self


def dump(message: Message) -> dict:
    """The message as JSON for Kafka, with `schema` as its key and times in ISO 8601."""
    return message.model_dump(mode="json", by_alias=True)
