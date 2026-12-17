"""A run's process for integration tests: `python run_child.py <config_dir> <run_id>`.

It does what the app's own run entry point does: load the config, open the engine with the test registry, write
the run's own log files, and execute the claimed run.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # tests/, for `helpers`

from helpers.engine import build_registry
from project_action_hub.core.config import load_config
from project_action_hub.core.logging import configure_run_logging
from project_action_hub.core.tasking import execute_run, open_engine


def main() -> int:
    config_dir, run_id = Path(sys.argv[1]), sys.argv[2]
    config = load_config(config_dir=config_dir, environ={})
    configure_run_logging(config.settings.logging, config.paths.logs_dir, run_id, environment="dev")
    engine = open_engine(config, build_registry())
    return execute_run(engine, run_id)


if __name__ == "__main__":
    sys.exit(main())
