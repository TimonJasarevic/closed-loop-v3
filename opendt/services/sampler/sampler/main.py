"""The sampler service: live from the FNS cluster, or replaying a recording."""

import logging
from pathlib import Path

from odt_common import load_config_from_env
from odt_common.service import run_with_kafka

from sampler.core import Sampler
from sampler.sources import LiveSource, ReplaySource

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)


def main() -> None:
    config = load_config_from_env()
    cfg = config.closed_loop
    if cfg is None:
        raise SystemExit("The sampler needs the closed_loop section (config/closed-loop.yaml)")
    if cfg.sampler.mode == "replay":
        source = ReplaySource(Path(cfg.sampler.replay_dir), cfg.sampler.replay_speed)
    else:
        source = LiveSource(cfg.cluster)
    run_with_kafka(Sampler(cfg, source), config, group_id="sampler", tick_s=0.5)


if __name__ == "__main__":
    main()
