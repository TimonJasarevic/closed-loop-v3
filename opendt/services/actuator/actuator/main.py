"""The actuator service. In manual mode it asks on the terminal: run it attached
(docker compose run actuator, or docker attach) so the y/n prompt reaches you."""

import logging

from odt_common import load_config_from_env
from odt_common.fns import KubeCluster
from odt_common.service import run_with_kafka

from actuator.core import Actuator

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)


def main() -> None:
    config = load_config_from_env()
    cfg = config.closed_loop
    if cfg is None:
        raise SystemExit("The actuator needs the closed_loop section (config/closed-loop.yaml)")
    cluster = KubeCluster(
        cfg.cluster.kubeconfig, cfg.cluster.namespace, cfg.cluster.job_label_selector
    )
    run_with_kafka(Actuator(cfg, cluster), config, group_id="actuator", tick_s=1.0)


if __name__ == "__main__":
    main()
