"""Configuration of OpenDT's services: the YAML file read at the start, and the runtime settings the
control panel changes through Kafka (sys.config); plus the files of a workload."""

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Strict(BaseModel):
    """A part of the config file; an unknown key is an error, so a typo fails at the start."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class KafkaTopicConfig(Strict):
    """Configuration for a single Kafka topic."""

    name: str = Field(..., description="The actual topic name")
    partitions: int = Field(default=1, description="Number of partitions", gt=0)
    replication_factor: int = Field(default=1, description="Replication factor", gt=0)
    config: dict[str, str] = Field(
        default_factory=dict, description="Key-value pairs for topic properties"
    )


# the topics the services talk through, by their logical name; a config's kafka.topics replaces them
TOPICS = {
    "workload": {"name": "dc.workload", "config": {"retention.ms": "86400000"}},  # 24 hours
    "power": {"name": "dc.power", "config": {"retention.ms": "3600000"}},  # 1 hour
    # compacted: the latest topology, kept at least an hour
    "topology": {
        "name": "dc.topology",
        "config": {"cleanup.policy": "compact", "min.compaction.lag.ms": "3600000"},
    },
    "system": {"name": "sys.config", "config": {"cleanup.policy": "compact"}},
    "sim_topology": {
        "name": "sim.topology",
        "config": {"cleanup.policy": "compact", "min.compaction.lag.ms": "0"},
    },
    # the closed loop's topics (models/control.py); the recorder keeps them on disk for longer
    "state": {"name": "dc.state", "config": {"retention.ms": "86400000"}},  # 24 hours
    "events": {"name": "dc.events", "config": {"retention.ms": "86400000"}},
    "recommendation": {"name": "ctl.recommendation", "config": {"retention.ms": "604800000"}},
    "action": {"name": "ctl.action", "config": {"retention.ms": "604800000"}},  # 7 days
}


class KafkaConfig(Strict):
    """Kafka infrastructure configuration."""

    topics: dict[str, KafkaTopicConfig] = Field(
        default_factory=lambda: {key: KafkaTopicConfig(**topic) for key, topic in TOPICS.items()},
        description="Topic configurations keyed by logical name",
    )


class GlobalConfig(Strict):
    """Global configuration parameters."""

    speed_factor: float = Field(
        default=10.0, description="Simulation speed: 1.0 = realtime, -1 = max speed, >1 = faster"
    )
    calibration_enabled: bool = Field(default=False, description="Enable power model calibration")

    @field_validator("speed_factor")
    @classmethod
    def validate_speed_factor(cls, v: float) -> float:
        """Validate speed factor is either -1 or positive."""
        if v != -1 and v <= 0:
            raise ValueError("speed_factor must be positive or -1 (max speed)")
        return v


class DcMockConfig(Strict):
    """DC-Mock service configuration."""

    workload: str = Field(..., description="Workload name (e.g., 'SURF')")
    heartbeat_frequency_minutes: int = Field(
        default=1,
        description="Frequency in simulation minutes for workload heartbeat messages",
        gt=0,
    )


class SimulatorConfig(Strict):
    """Simulator service configuration."""

    simulation_frequency_minutes: int = Field(
        default=15, description="Simulation frequency in minutes (simulated time)", gt=0
    )


class CalibratorConfig(Strict):
    """Calibrator service configuration."""

    calibrated_property: str = Field(
        default="cpuPowerModel.calibrationFactor",
        description="Dot-notation path to topology property to calibrate",
    )
    min_value: float = Field(default=3, description="Lowest value of the property to test", gt=0)
    max_value: float = Field(default=9, description="Highest value of the property to test", gt=0)
    linspace_points: int = Field(default=7, description="Number of linspace points to test", gt=1)
    max_parallel_workers: int = Field(
        default=4, description="Maximum number of parallel OpenDC simulations", gt=0
    )
    mape_window_minutes: int = Field(
        default=1440,  # 24 hours in minutes
        description="Rolling time window in minutes for MAPE calculation",
        gt=0,
    )


class ServicesConfig(Strict):
    """Configuration for all services."""

    dc_mock: DcMockConfig = Field(alias="dc-mock")
    simulator: SimulatorConfig
    calibrator: CalibratorConfig | None = Field(
        None, description="Calibrator config (only required if calibration_enabled=true)"
    )


class ThresholdRuleConfig(Strict):
    """The threshold policy's rule, in the form of Lorido-Botran et al. (Autoscaling_approaches)."""

    up_busy_fraction: float = Field(default=0.80, description="Add a worker above this", gt=0, le=1)
    up_for_s: int = Field(default=60, description="...for this long", ge=0)
    down_busy_fraction: float = Field(default=0.40, description="Remove one below this", ge=0, lt=1)
    down_for_s: int = Field(default=180, description="...for this long", ge=0)
    cooldown_s: int = Field(default=180, description="No action this long after one", ge=0)
    check_period_s: int = Field(default=10, description="How often the rule is checked", gt=0)

    @model_validator(mode="after")
    def down_below_up(self) -> "ThresholdRuleConfig":
        if self.down_busy_fraction >= self.up_busy_fraction:
            raise ValueError("down_busy_fraction must be below up_busy_fraction")
        return self


class ClusterAccessConfig(Strict):
    """How our services reach the FNS cluster (kubeconfig from a gitignored, mounted path)."""

    kubeconfig: str = Field(default="/app/secrets/kubeconfig")
    namespace: str = Field(default="fns-demo", description="Namespace of the adapter and Jobs")
    observer_target: str = Field(default="deployment/image-batch-adapter")
    observer_container: str = Field(default="opendt-observer")
    observer_dir: str = Field(default="/var/lib/opendt")
    job_label_selector: str = Field(
        default="continuum.atlarge.nl/workload=image-batch", description="FNS job_submitter.py"
    )


class SamplerConfig(Strict):
    """The sampler: live from the cluster, or replaying a recorded observer directory."""

    mode: Literal["live", "replay"] = Field(default="live")
    replay_dir: str = Field(default="/app/recording", description="Observer files to replay")
    replay_speed: float = Field(default=1.0, description="1 = real time, -1 = as fast as possible")


class ForecastConfig(Strict):
    """Observation-only arrival forecasting; no workload-generator parameters."""

    method: Literal["rolling_average", "periodic"] = "rolling_average"
    history_s: int = Field(default=3600, gt=0)
    bin_s: int = Field(default=10, gt=0)
    min_cycles: int = Field(default=3, ge=3)
    min_bins: int = Field(default=24, ge=12)
    significance: float = Field(default=0.01, gt=0, lt=1)
    min_r_squared: float = Field(default=0.15, gt=0, lt=1)
    min_validation_gain: float = Field(default=0.05, ge=0, lt=1)

    @model_validator(mode="after")
    def history_covers_bins(self) -> "ForecastConfig":
        if self.history_s < self.bin_s * self.min_bins:
            raise ValueError("forecast history_s must cover min_bins complete bins")
        return self


class ClosedLoopConfig(Strict):
    """The closed loop on the FNS cluster (CLAUDE.md, section 8); absent in the in-silico config."""

    policy: Literal["twin", "threshold", "static"] = Field(default="twin")
    actuator_mode: Literal["manual", "auto", "dry-run"] = Field(
        default="manual", description="manual asks y/n; auto applies; dry-run only prints"
    )
    seed: int = Field(default=42, description="Seed of the estimator's sampled arrivals")
    slots_per_worker: int = Field(default=4, description="FNS C-1 rule: 5 cores, 4 slots", gt=0)
    slo_p95_busy: float = Field(
        default=0.80, description="Steering SLO: max predicted p95 busy fraction", gt=0, le=1
    )
    deadline_s: float = Field(default=120, description="Measured only: Job response time", gt=0)
    decision_period_s: int = Field(default=90, description="Twin policy cadence", gt=0)
    horizon_s: int = Field(default=600, description="What-if horizon", gt=0)
    window_s: int = Field(default=300, description="Arrival-rate window", gt=0)
    forecast: ForecastConfig = Field(default_factory=ForecastConfig)
    warmup_s: int = Field(default=600, description="Policies only observe at first", ge=0)
    state_period_s: float = Field(default=5, description="dc.state every this often", gt=0)
    heartbeat_lag_s: int = Field(default=120, description="Heartbeats this far behind", ge=0)
    freshness_s: int = Field(default=120, description="Older state or advice is stale", gt=0)
    boot_delay_s: int = Field(default=120, description="Wait before uncordoning (VM boot)", ge=0)
    min_workers: int = Field(default=1, gt=0)
    max_workers: int = Field(default=6, gt=0)
    starting_workers: dict[Literal["twin", "threshold", "static"], int] = Field(
        default_factory=lambda: {"twin": 4, "threshold": 4, "static": 5}
    )
    candidate_deltas: list[int] = Field(
        default_factory=lambda: [-1, 0, 1],
        description="Worker-count changes the twin simulates (0 = keep); within -2..2. A +2 or -2 "
        "outcome is applied as one step (one worker per decision)",
    )
    selection_objective: Literal["fewest_workers_within_slo", "min_energy_within_slo"] = Field(
        default="fewest_workers_within_slo",
        description="How the twin picks among candidates that meet the SLO",
    )
    threshold: ThresholdRuleConfig = Field(default_factory=lambda: ThresholdRuleConfig())
    core_speed_mhz: float = Field(
        default=2100, description="Worker core speed for OpenDC, until a Job profile is known", gt=0
    )
    idle_power_w: float = Field(default=25, description="Estimated energy: power at idle", ge=0)
    max_power_w: float = Field(default=174, description="Estimated energy: power at 100%", gt=0)
    default_job_s: float = Field(
        default=30, description="Job duration until Jobs complete (setup profile)", gt=0
    )
    profile_jobs: int = Field(default=20, description="Completed Jobs in the profile median", gt=0)
    confirm_timeout_s: int = Field(default=60, description="Wait this long for dc.state", gt=0)
    cluster: ClusterAccessConfig = Field(default_factory=lambda: ClusterAccessConfig())
    sampler: SamplerConfig = Field(default_factory=lambda: SamplerConfig())

    @model_validator(mode="after")
    def deltas_valid(self) -> "ClosedLoopConfig":
        deltas = self.candidate_deltas
        if 0 not in deltas or len(set(deltas)) != len(deltas):
            raise ValueError("candidate_deltas must contain 0 (keep) and no repeats")
        if any(abs(d) > 2 for d in deltas):
            raise ValueError("candidate_deltas must be within -2..2")
        return self

    @model_validator(mode="after")
    def workers_in_range(self) -> "ClosedLoopConfig":
        if self.min_workers > self.max_workers:
            raise ValueError("min_workers must not exceed max_workers")
        for policy, count in self.starting_workers.items():
            if not self.min_workers <= count <= self.max_workers:
                raise ValueError(f"starting_workers.{policy} must be within min/max workers")
        return self


class WorkloadMetadata(BaseModel):
    """Workload-specific metadata and configuration."""

    name: str = Field(..., description="Workload name")
    description: str | None = Field(default=None, description="Workload description")
    consumption_offset_ms: int = Field(
        default=0, description="Offset in ms to add to consumption timestamps"
    )

    @classmethod
    def load(cls, path: Path) -> "WorkloadMetadata":
        """Load workload metadata from YAML file."""
        if not path.exists():
            # Return default if file doesn't exist
            return cls(name=path.parent.name)

        with open(path) as f:
            data = yaml.safe_load(f)

        # Extract relevant fields
        timestamps = data.get("timestamps", {})
        return cls(
            name=data.get("name", path.parent.name),
            description=data.get("description"),
            consumption_offset_ms=timestamps.get("consumption_offset_ms", 0),
        )


@dataclass
class WorkloadContext:
    """The files of a workload, in its folder (e.g., workload/SURF)."""

    workload_dir: Path

    def __post_init__(self):
        self.consumption_offset_ms = WorkloadMetadata.load(
            self.workload_dir / "workload.yaml"
        ).consumption_offset_ms

    @property
    def tasks_file(self) -> Path:
        return self.workload_dir / "tasks.parquet"

    @property
    def fragments_file(self) -> Path:
        return self.workload_dir / "fragments.parquet"

    @property
    def consumption_file(self) -> Path:
        return self.workload_dir / "consumption.parquet"

    @property
    def topology_file(self) -> Path:
        return self.workload_dir / "topology.json"

    def get_file_status(self) -> dict[str, bool]:
        """Which of the workload's files exist."""
        return {
            "tasks": self.tasks_file.exists(),
            "fragments": self.fragments_file.exists(),
            "consumption": self.consumption_file.exists(),
            "topology": self.topology_file.exists(),
        }


class AppConfig(Strict):
    """Main application configuration."""

    global_config: GlobalConfig = Field(alias="global", default_factory=lambda: GlobalConfig())
    services: ServicesConfig
    kafka: KafkaConfig = Field(default_factory=lambda: KafkaConfig())
    closed_loop: ClosedLoopConfig | None = Field(
        None, description="The closed loop on the FNS cluster (config/closed-loop.yaml)"
    )

    @model_validator(mode="after")
    def validate_calibration_config(self) -> "AppConfig":
        """Calibration needs the calibrator's settings."""
        if self.global_config.calibration_enabled and self.services.calibrator is None:
            raise ValueError(
                "Calibration is enabled (global.calibration_enabled=true) but "
                "services.calibrator configuration is missing. Either disable calibration "
                "or provide calibrator configuration."
            )
        return self

    @property
    def workload(self) -> str:
        """Get workload name from dc-mock config."""
        return self.services.dc_mock.workload

    @property
    def calibration_enabled(self) -> bool:
        """Check if calibration is enabled."""
        return self.global_config.calibration_enabled

    @classmethod
    def load(cls, path: str | Path) -> "AppConfig":
        """Load configuration from YAML file."""
        config_path = Path(path)

        if not config_path.exists():
            raise FileNotFoundError(f"Config file not found: {config_path}")

        with open(config_path) as f:
            data = yaml.safe_load(f)

        if not data:
            raise ValueError(f"Empty or invalid YAML in {config_path}")

        return cls(**data)


# the runtime settings on sys.config, by key: the API sends them, the services follow them
SPEED_FACTOR = "global.speed_factor"
SCHEDULER = "simulator.scheduler"
PARALLEL_RUNS = "calibrator.max_parallel_workers"
CALIBRATION = "calibrator.enabled"
CALIBRATION_MIN = "calibrator.min_value"
CALIBRATION_MAX = "calibrator.max_value"
CALIBRATION_POINTS = "calibrator.linspace_points"
MAPE_WINDOW = "calibrator.mape_window_minutes"


class DynamicConfigEvent(BaseModel):
    """Event model for runtime configuration updates via Kafka.

    Published to topic: sys.config

    Example:
        {
            "setting_key": "simulation.speed_factor",
            "new_value": 5.0,
            "timestamp": "2024-01-01T12:00:00Z",
            "source": "api"
        }
    """

    setting_key: str = Field(
        ..., description="Dot-notation path to setting (e.g., 'simulation.speed_factor')"
    )
    new_value: Any = Field(..., description="New value for the setting")
    timestamp: str | None = Field(None, description="ISO timestamp of when the change was made")
    source: str | None = Field(
        None, description="Source of the configuration change (e.g., 'api', 'admin')"
    )


def load_config_from_env(env_var: str = "CONFIG_FILE") -> AppConfig:
    """Load configuration from path specified in environment variable."""
    config_path = os.getenv(env_var)
    if not config_path:
        raise ValueError(f"Environment variable {env_var} not set")

    return AppConfig.load(config_path)
