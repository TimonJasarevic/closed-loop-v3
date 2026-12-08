"""The decision service: decides on its policy's cadence and publishes ctl.recommendation."""

import logging
import os
from pathlib import Path

from odt_common import load_config_from_env
from odt_common.fns import KubeCluster
from odt_common.odc_runner import OpenDCRunner
from odt_common.service import run_with_kafka

from decision.loop import Decision

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)


def main() -> None:
    config = load_config_from_env()
    cfg = config.closed_loop
    if cfg is None:
        raise SystemExit(
            "The decision loop needs the closed_loop section (config/closed-loop.yaml)"
        )
    cluster = KubeCluster(
        cfg.cluster.kubeconfig, cfg.cluster.namespace, cfg.cluster.job_label_selector
    )
    runner = OpenDCRunner() if cfg.policy == "twin" else None
    work_dir = Path(os.getenv("DATA_DIR", "/app/data")) / os.getenv("RUN_ID", "run") / "whatif"
    decision = Decision(cfg, cluster, runner, work_dir)
    run_with_kafka(decision, config, group_id="decision", tick_s=1.0)


if __name__ == "__main__":
    main()
