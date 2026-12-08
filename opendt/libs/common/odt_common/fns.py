"""The FNS cluster as our services see it (`FNS`): its topology for OpenDT, and the cluster
operations of the new physical orchestrator (sampler + actuator, supervisor comment 5.2).

`Cluster` is what the decision loop's state check reads and what the actuator steers. Two
implementations: `KubeCluster` (the real cluster, through the Kubernetes API) and
`odt_common.fns_sim.SimulatedCluster` (a stand-in for tests and offline test runs).

A Job counts as running when its Pod runs and as queued before; this follows how the FNS observer
classifies Jobs in cluster-state.jsonl (opendt_observer.py `_state_job_record`, Continuum 0a72e11),
so the state check compares like with like.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from odt_common.config import ClosedLoopConfig
from odt_common.models import Topology, TopologySnapshot
from odt_common.models.control import StateCounts

GIB = 1024**3
CONTROL_PLANE = ("node-role.kubernetes.io/control-plane", "node-role.kubernetes.io/master")


@dataclass(frozen=True)
class Worker:
    """A worker node now: accepting new Jobs or not, and its running Jobs."""

    name: str
    accepting: bool
    running: int


class Cluster(Protocol):
    """Read and steer the cluster: read-only counts and workers, and cordon / uncordon."""

    def workers(self) -> list[Worker]: ...

    def counts(self) -> StateCounts: ...

    def cordon(self, name: str) -> None: ...

    def uncordon(self, name: str) -> None: ...


def topology(accepting: int, cfg: ClosedLoopConfig) -> Topology:
    """The real topology for OpenDT's shadow twin: the accepting workers, with their Job slots as
    cores (C-1 rule) at the configured speed and the configured power model (estimated energy)."""
    host = {
        "name": "fns-worker",
        "count": max(accepting, 1),  # OpenDT's topology needs a host; 0 accepting is not steered
        "cpu": {"coreCount": cfg.slots_per_worker, "coreSpeed": cfg.core_speed_mhz},
        "memory": {"memorySize": 8 * GIB},
        "cpuPowerModel": {
            "modelType": "mse",
            "power": cfg.max_power_w,
            "idlePower": cfg.idle_power_w,
            "maxPower": cfg.max_power_w,
        },
    }
    return Topology(clusters=[{"name": "fns", "hosts": [host]}])


def topology_snapshot(accepting: int, cfg: ClosedLoopConfig, at: datetime | None = None) -> dict:
    """A dc.topology message (TopologySnapshot as JSON)."""
    snapshot = TopologySnapshot(
        timestamp=at or datetime.now(UTC), topology=topology(accepting, cfg)
    )
    return snapshot.model_dump(mode="json")


class KubeCluster:
    """The real FNS cluster through the Kubernetes Python client (kubeconfig from a mounted,
    gitignored file). Reads are read-only; only cordon and uncordon change the cluster."""

    def __init__(self, kubeconfig: str, namespace: str, job_label_selector: str):
        from kubernetes import client, config  # only the services that touch the cluster need it

        config.load_kube_config(config_file=kubeconfig)
        self.core = client.CoreV1Api()
        self.batch = client.BatchV1Api()
        self.namespace = namespace
        self.selector = job_label_selector

    def _nodes(self) -> list:
        return [
            node
            for node in self.core.list_node().items
            if not any(label in (node.metadata.labels or {}) for label in CONTROL_PLANE)
        ]

    def _pods(self) -> list:
        pods = self.core.list_namespaced_pod(self.namespace, label_selector=self.selector).items
        return [p for p in pods if p.status.phase not in ("Succeeded", "Failed")]

    def workers(self) -> list[Worker]:
        running: dict[str, int] = {}
        for pod in self._pods():
            if pod.status.phase == "Running" and pod.spec.node_name:
                running[pod.spec.node_name] = running.get(pod.spec.node_name, 0) + 1
        workers = []
        for node in self._nodes():
            ready = any(
                c.type == "Ready" and c.status == "True" for c in node.status.conditions or []
            )
            accepting = ready and not node.spec.unschedulable
            workers.append(
                Worker(node.metadata.name, accepting, running.get(node.metadata.name, 0))
            )
        return sorted(workers, key=lambda w: w.name)

    def counts(self) -> StateCounts:
        """Non-terminal Jobs (a queued Job may have no Pod yet): running if its Pod runs."""
        jobs = self.batch.list_namespaced_job(self.namespace, label_selector=self.selector).items
        live = {
            j.metadata.uid
            for j in jobs
            if not any(
                c.type in ("Complete", "Failed") and c.status == "True"
                for c in (j.status.conditions or [])
            )
        }
        running = {
            ref.uid
            for pod in self._pods()
            if pod.status.phase == "Running"
            for ref in (pod.metadata.owner_references or [])
            if ref.uid in live
        }
        return StateCounts(
            workers=sum(w.accepting for w in self.workers()),
            running=len(running),
            queued=len(live) - len(running),
        )

    def _set_unschedulable(self, name: str, value: bool) -> None:
        self.core.patch_node(name, {"spec": {"unschedulable": value}})

    def cordon(self, name: str) -> None:
        self._set_unschedulable(name, True)

    def uncordon(self, name: str) -> None:
        self._set_unschedulable(name, False)
