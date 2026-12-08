"""The recorder service: writes every closed-loop message to runs/<run-id>/."""

import logging
import os
from pathlib import Path

from odt_common import load_config_from_env
from odt_common.service import run_with_kafka

from recorder.core import Recorder

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)


def main() -> None:
    config = load_config_from_env()
    run_dir = Path(os.getenv("RUNS_DIR", "/app/runs")) / os.getenv("RUN_ID", "run")
    extra = {"system": os.getenv("SYSTEM")} if os.getenv("SYSTEM") else None
    recorder = Recorder(run_dir, config, os.getenv("SCENARIO", "unspecified"), Path("/app"), extra)
    try:
        run_with_kafka(recorder, config, group_id=f"recorder-{run_dir.name}", tick_s=1.0)
    finally:
        recorder.close()


if __name__ == "__main__":
    main()
