"""The recorder (CLAUDE.md 6.7): every message of the closed loop's topics and dc.workload, one JSON
line each, in runs/<run-id>/<topic>.jsonl, plus runs/<run-id>/metadata.json (git commit, config,
seed, policy, scenario, start and end, package versions). With the shadow twin's results it is the
twinning log (supervisor comment 5.5) the analysis reads. Raw run data is never edited afterwards.
"""

import json
import os
import subprocess
from datetime import datetime, timedelta
from importlib import metadata as packages
from pathlib import Path
from typing import Any

from odt_common.config import AppConfig
from odt_common.service import Out

TOPICS = ["workload", "topology", "sim_topology", "state", "events", "recommendation", "action"]
PACKAGES = ["odt-common", "pydantic", "kafka-python", "pyarrow", "pandas", "kubernetes"]


def git_commit(repo: Path) -> str | None:
    """GIT_COMMIT if set (containers have no .git), else the repository's HEAD."""
    if os.getenv("GIT_COMMIT"):
        return os.getenv("GIT_COMMIT")
    try:
        return subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def versions() -> dict[str, str | None]:
    out = {}
    for name in PACKAGES:
        try:
            out[name] = packages.version(name)
        except packages.PackageNotFoundError:
            out[name] = None
    return out


class Recorder:
    topics = TOPICS

    def __init__(self, run_dir: Path, config: AppConfig, scenario: str, repo: Path, extra=None):
        self.run_dir = Path(run_dir)
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.names = {logical: t.name for logical, t in config.kafka.topics.items()}
        cfg = config.closed_loop
        self.metadata = {
            "run_id": self.run_dir.name,
            "git_commit": git_commit(repo),
            "config": config.model_dump(mode="json", by_alias=True),
            "seed": cfg.seed if cfg else None,
            "policy": cfg.policy if cfg else None,
            "scenario": scenario,
            "start": None,
            "end": None,
            "messages": {},
            "packages": versions(),
            **(extra or {}),
        }
        self.files: dict[str, Any] = {}
        self.next_flush: datetime | None = None

    def on_message(self, topic: str, value: dict[str, Any], now: datetime) -> list[Out]:
        name = self.names[topic]
        if name not in self.files:
            self.files[name] = (self.run_dir / f"{name}.jsonl").open("a", encoding="utf-8")
        self.files[name].write(json.dumps(value) + "\n")
        self.metadata["start"] = self.metadata["start"] or now.isoformat()
        self.metadata["end"] = now.isoformat()
        self.metadata["messages"][name] = self.metadata["messages"].get(name, 0) + 1
        return []

    def tick(self, now: datetime) -> list[Out]:
        if self.next_flush is None or now >= self.next_flush:
            self.flush()
            self.next_flush = now + timedelta(seconds=30)
        return []

    def flush(self) -> None:
        for f in self.files.values():
            f.flush()
        (self.run_dir / "metadata.json").write_text(
            json.dumps(self.metadata, indent=2), encoding="utf-8"
        )

    def close(self) -> None:
        self.flush()
        for f in self.files.values():
            f.close()
        self.files = {}
