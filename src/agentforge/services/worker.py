"""One bounded worker process per local queue; graceful signals drain cleanup."""

import argparse
import fcntl
import os
import signal
import stat
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from agentforge.api.discovery import Discovery
from agentforge.providers.openai import OpenAIProvider
from agentforge.sandbox.runner import SandboxConfig, SandboxRunner
from agentforge.services.runs import RunService
from agentforge.services.store import RunStore, ServiceError


@contextmanager
def worker_lock(store: RunStore) -> Iterator[None]:
    fd = os.open(store.directory / "worker.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ServiceError("UNAVAILABLE", "Invalid worker lock file.")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ServiceError("CONFLICT", "Another worker already owns this queue.") from None
        yield
    finally:
        os.close(fd)


def work(service: RunService, stop: threading.Event, *, once: bool = False) -> None:
    with worker_lock(service.store):
        if service.store.recover():
            # Stop on recovery; the operator must investigate unconfirmed cleanup
            # before explicitly starting another worker for other queued groups.
            return
        while not stop.is_set():
            claimed = service.store.claim()
            if claimed is not None:
                service.execute(*claimed)
                # Uncertain execution must stop this worker, never automatically retry.
                if service.store.get(claimed[0].run_id).status == "unknown":
                    return
            if once:
                return
            if claimed is None:
                stop.wait(0.25)


def main() -> None:
    parser = argparse.ArgumentParser(description="AgentForge durable local run worker")
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--state-dir", type=Path, default=Path(".agentforge-state"))
    parser.add_argument("--docker-host", required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--once", action="store_true", help="Process at most one queued run.")
    parser.add_argument("--judge-model", help="Opt in to hosted judging with this dated snapshot.")
    args = parser.parse_args()
    try:
        provider = OpenAIProvider(model=args.judge_model) if args.judge_model else None
    except ValueError:
        parser.error("live judging requires a dated model and valid OPENAI_API_KEY")
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    try:
        sandbox = SandboxRunner(SandboxConfig(args.docker_host, args.image))
        service = RunService(Discovery(args.root, sandbox, provider), RunStore(args.state_dir))
        work(service, stop, once=args.once)
    except (ValueError, OSError):
        parser.exit(1, "Worker unavailable; verify local state and runtime configuration.\n")


if __name__ == "__main__":
    main()
