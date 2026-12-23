"""`python -m eclume_worker`: the GPU worker, as the image starts it."""

from __future__ import annotations

import logging.config

from arq.logs import default_log_config
from arq.worker import get_kwargs

from eclume_worker.worker import GpuWorker, WorkerSettings


def main() -> None:
    """What the `arq` command does for a settings class, with the worker that knows the hold."""
    logging.config.dictConfig(default_log_config(verbose=False))
    GpuWorker(**get_kwargs(WorkerSettings)).run()


if __name__ == "__main__":
    main()
