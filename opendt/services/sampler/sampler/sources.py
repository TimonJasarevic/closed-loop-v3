"""Where the sampler's observations come from (CLAUDE.md 6.1, modes):

- `LiveSource`: the FNS observer's files in the adapter Pod, followed with `kubectl exec ... tail
  -F`, and node CPU from metrics-server;
- `ReplaySource`: a recorded observer directory, replayed at a chosen speed, with its times moved to
  now so the rest of the loop sees a live cluster;
- `SimSource`: the stand-in cluster of odt_common.fns_sim, for tests and offline test runs.
"""

import json
import logging
import queue
import subprocess
import threading
from datetime import datetime
from pathlib import Path

from odt_common.config import ClusterAccessConfig
from odt_common.fns_sim import SimulatedCluster, iso

from sampler.core import Batch, parse_time

logger = logging.getLogger(__name__)
FILES = {
    "cluster_states": "cluster-state.jsonl",
    "workloads": "workload.jsonl",
    "resources": "resource-snapshots.jsonl",
}


class SimSource:
    """The stand-in cluster, observed now (the caller advances it)."""

    def __init__(self, cluster: SimulatedCluster):
        self.cluster = cluster

    def poll(self, now: datetime) -> Batch:
        return Batch(
            cluster_states=[self.cluster.cluster_state_record()],
            workloads=self.cluster.take_completed(),
            node_cpu=self.cluster.node_cpu(),
        )


def _record_time(kind: str, record: dict) -> datetime:
    """When the observer wrote the record: a completed task when it completed."""
    if kind == "workloads":
        source = record.get("source", {})
        return parse_time(source.get("completion_time") or record["timestamp"])
    return parse_time(record.get("timestamp") or record["capture_time"])


def shift_times(value, offset):
    """The record with every ISO time (keys `timestamp` and `*_time`) moved by offset."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if isinstance(item, str) and (key == "timestamp" or key.endswith("_time")):
                try:
                    out[key] = iso(parse_time(item) + offset)
                    continue
                except ValueError:
                    pass
            out[key] = shift_times(item, offset)
        return out
    if isinstance(value, list):
        return [shift_times(item, offset) for item in value]
    return value


class ReplaySource:
    """A recorded observer directory (cluster-state.jsonl, workload.jsonl, and if present
    resource-snapshots.jsonl), played back from its first record at `speed` (-1: all at once)."""

    def __init__(self, directory: Path, speed: float = 1.0):
        self.records: list[tuple[datetime, str, dict]] = []
        for kind, name in FILES.items():
            path = Path(directory) / name
            if not path.exists():
                continue
            for line in path.read_text().splitlines():
                if line.strip():
                    record = json.loads(line)
                    self.records.append((_record_time(kind, record), kind, record))
        if not self.records:
            raise FileNotFoundError(f"No observer records in {directory}")
        self.records.sort(key=lambda r: r[0])
        self.start = self.records[0][0]
        self.speed = speed
        self.began: datetime | None = None

    def poll(self, now: datetime) -> Batch:
        if self.began is None:
            self.began = now
        elapsed = now - self.began
        until = self.start + (
            elapsed * self.speed if self.speed > 0 else self.records[-1][0] - self.start
        )
        offset = now - until  # recorded time + offset = now
        batch = Batch()
        while self.records and self.records[0][0] <= until:
            _, kind, record = self.records.pop(0)
            getattr(batch, kind).append(shift_times(record, offset))
        return batch

    def done(self) -> bool:
        return not self.records


class LiveSource:
    """The live observer files through kubectl, one follower thread per file."""

    def __init__(self, cfg: ClusterAccessConfig, kubectl: str = "kubectl"):
        self.cfg = cfg
        self.lines: queue.Queue[tuple[str, dict]] = queue.Queue()
        for kind, name in FILES.items():
            start = "1" if kind == "cluster_states" else "+1"  # history: all tasks, latest state
            command = [
                kubectl, "--kubeconfig", cfg.kubeconfig, "exec", "-n", cfg.namespace,
                cfg.observer_target, "-c", cfg.observer_container, "--",
                "tail", "-n", start, "-F", f"{cfg.observer_dir}/{name}",
            ]  # fmt: skip
            threading.Thread(target=self._follow, args=(kind, command), daemon=True).start()
        self.metrics = None
        try:
            from kubernetes import client, config

            config.load_kube_config(config_file=cfg.kubeconfig)
            self.metrics = client.CustomObjectsApi()
            self.nodes = client.CoreV1Api()
        except Exception:
            logger.warning("No metrics-server access: CPU from the observer's resource samples")

    def _follow(self, kind: str, command: list[str]) -> None:
        while True:  # kubectl exec ends when the Pod restarts: follow again
            process = subprocess.Popen(command, stdout=subprocess.PIPE, text=True)
            for line in process.stdout:
                if line.strip():
                    try:
                        self.lines.put((kind, json.loads(line)))
                    except json.JSONDecodeError:
                        logger.warning(f"Unreadable {kind} line skipped")
            logger.warning(f"Following {kind} stopped (exit {process.wait()}); restarting")

    def _node_cpu(self) -> dict[str, float] | None:
        if self.metrics is None:
            return None
        try:
            usage = self.metrics.list_cluster_custom_object("metrics.k8s.io", "v1beta1", "nodes")
            capacity = {
                n.metadata.name: _cores(n.status.allocatable["cpu"])
                for n in self.nodes.list_node().items
            }
            return {
                item["metadata"]["name"]: _cores(item["usage"]["cpu"])
                / capacity[item["metadata"]["name"]]
                for item in usage["items"]
                if capacity.get(item["metadata"]["name"])
            }
        except Exception:
            logger.warning("metrics-server read failed", exc_info=True)
            return None

    def poll(self, now: datetime) -> Batch:
        batch = Batch(node_cpu=self._node_cpu())
        while True:
            try:
                kind, record = self.lines.get_nowait()
            except queue.Empty:
                return batch
            getattr(batch, kind).append(record)


def _cores(quantity: str) -> float:
    """A Kubernetes CPU quantity in cores: 250m, 1500000n, 2."""
    units = {"n": 1e-9, "u": 1e-6, "m": 1e-3}
    if quantity[-1] in units:
        return float(quantity[:-1]) * units[quantity[-1]]
    return float(quantity)
