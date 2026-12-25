"""The wait loop of the GPU e2e, driven without a GPU against a local fake Redis that misbehaves."""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import socket
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, BinaryIO

import pytest
from arq.jobs import serialize_job

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="a full accept backlog only drops SYNs on Linux")

_spec = importlib.util.spec_from_file_location("gpu_e2e_wait", Path(__file__).with_name("test_gpu_e2e.py"))
gpu_e2e = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gpu_e2e)

RECORDING = "rec-1"
# Longer than the loop's sleep between polls, so the next poll meets the fault.
OUTAGE_S = 4.0


class FakeRedis:
    """The commands the loop sends, plus one fault: `refused`, `slow`, `silent`, `gone` or `exec_lost`."""

    def __init__(self, fault: str | None = None, reply: str | None = "ingest_transcript") -> None:
        self.fault, self.reply = fault, reply
        self.data: dict[str, Any] = {}
        self.zsets: dict[str, dict[str, float]] = {}
        self.clients: list[socket.socket] = []
        self.silent_until = 0.0
        self.closed = False
        self.lock = threading.Lock()
        self.listener = self._listen(0, 16)
        self.port = self.listener.getsockname()[1]
        self._serve(self.listener)

    def close(self) -> None:
        self.closed = True
        self._drop()

    def _listen(self, port: int, backlog: int) -> socket.socket:
        listener = socket.socket()
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", port))
        listener.listen(backlog)
        return listener

    def _serve(self, listener: socket.socket) -> None:
        def accept() -> None:
            with contextlib.suppress(OSError):
                while True:
                    client, _ = listener.accept()
                    self.clients.append(client)
                    threading.Thread(target=self._session, args=(client,), daemon=True).start()

        threading.Thread(target=accept, daemon=True).start()

    def _drop(self) -> None:
        # shutdown wakes the threads blocked in accept() and recv(); close alone leaves the port listening.
        for sock in [self.listener, *self.clients]:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
            sock.close()
        self.clients.clear()

    def _break(self) -> None:
        fault, self.fault = self.fault, None
        if fault == "silent":
            self.silent_until = time.monotonic() + OUTAGE_S
            for client in self.clients:
                with contextlib.suppress(OSError):
                    client.shutdown(socket.SHUT_RDWR)
            return
        self._drop()
        if fault == "gone":
            return
        filler = None
        if fault == "slow":
            # One pending connection fills a zero backlog: the next SYNs are dropped until it is accepted.
            self.listener = self._listen(self.port, 0)
            filler = socket.create_connection(("127.0.0.1", self.port))

        def recover() -> None:
            time.sleep(OUTAGE_S)
            if self.closed:
                return
            if filler is None:
                self.listener = self._listen(self.port, 16)
            else:
                filler.close()
            self._serve(self.listener)

        threading.Thread(target=recover, daemon=True).start()

    def _session(self, client: socket.socket) -> None:
        silent = time.monotonic() < self.silent_until
        queued: list[list[bytes]] | None = None
        with contextlib.suppress(OSError, ValueError), client.makefile("rb") as stream:
            while command := _read_command(stream):
                if silent:
                    continue
                name = command[0].upper()
                if name == b"MULTI":
                    queued = []
                    out = b"+OK\r\n"
                elif name == b"EXEC":
                    if self.fault == "exec_lost":
                        self.fault = None
                        client.shutdown(socket.SHUT_RDWR)
                        return
                    replies = [self._run(c) for c in queued or []]
                    queued = None
                    out = b"*%d\r\n%s" % (len(replies), b"".join(replies))
                elif queued is not None:
                    queued.append(command)
                    out = b"+QUEUED\r\n"
                else:
                    out = self._run(command)
                client.sendall(out)
                polled = name == b"ZRANGE"
                if polled and self.fault not in (None, "exec_lost"):
                    with self.lock:
                        if self.fault:
                            self._break()

    def _run(self, command: list[bytes]) -> bytes:
        name, args = command[0].upper(), [a.decode("latin-1") for a in command[1:]]
        reply = b"+OK\r\n"
        if name == b"EXISTS":
            reply = b":%d\r\n" % sum(key in self.data for key in args)
        elif name == b"PSETEX":
            self.data[args[0]] = command[3]
        elif name == b"ZADD":
            self.zsets.setdefault(args[0], {})[args[2]] = float(args[1])
            self._answer(args[0])
            reply = b":1\r\n"
        elif name == b"ZRANGE":
            jobs = self.zsets.get(args[0], {}).items()
            reply = _array([v for member, score in jobs for v in (member.encode(), b"%d" % score)])
        elif name == b"GET":
            reply = _bulk(self.data[args[0]]) if args[0] in self.data else b"$-1\r\n"
        elif name == b"HGETALL":
            reply = _array([b"pct", b"100"])
        elif name == b"TTL":
            reply = b":60\r\n"
        return reply

    def _answer(self, queue: str) -> None:
        """What the worker would do: put the return job on the default queue."""
        if queue != "eclume:gpu" or self.reply is None:
            return
        args = (RECORDING, "audio_download_failed") if self.reply == "transcription_failed" else (RECORDING,)
        self.data["arq:job:return"] = serialize_job(self.reply, args, {}, None, 0)
        self.zsets["eclume:default"] = {"return": 0}
        if self.fault and self.fault != "exec_lost":
            # The first poll meets an empty queue and triggers the fault; the job shows after it.
            self.zsets["eclume:default"] = {}
            threading.Timer(1.0, lambda: self.zsets.update({"eclume:default": {"return": 0}})).start()


def _read_command(stream: BinaryIO) -> list[bytes] | None:
    header = stream.readline()
    if not header:
        return None
    parts = []
    for _ in range(int(header[1:])):
        size = int(stream.readline()[1:])
        parts.append(stream.read(size + 2)[:-2])
    return parts


def _bulk(value: bytes) -> bytes:
    return b"$%d\r\n%s\r\n" % (len(value), value)


def _array(values: list[bytes]) -> bytes:
    return b"*%d\r\n%s" % (len(values), b"".join(map(_bulk, values)))


Wait = Callable[..., tuple[Any, dict]]


@pytest.fixture
def wait(monkeypatch: pytest.MonkeyPatch) -> Iterator[Wait]:
    servers: list[FakeRedis] = []

    def run(timeout_s: float = 30, io_timeout_s: float = 2, **server: Any) -> tuple[Any, dict]:
        fake = FakeRedis(**server)
        servers.append(fake)
        monkeypatch.setattr(gpu_e2e, "REDIS_URL", f"redis://127.0.0.1:{fake.port}/0")
        monkeypatch.setattr(gpu_e2e, "TIMEOUT_S", timeout_s)
        monkeypatch.setattr(gpu_e2e, "POLL_S", 0.2, raising=False)
        monkeypatch.setattr(gpu_e2e, "REDIS_TIMEOUT_S", io_timeout_s, raising=False)
        # The outer bound is for a loop that ignores its own deadline.
        return asyncio.run(asyncio.wait_for(gpu_e2e.enqueue_and_wait(RECORDING, "audio.ogg", {}), 45))

    yield run
    for fake in servers:
        fake.close()


@pytest.mark.parametrize("fault", ["refused", "slow", "silent", "exec_lost"])
def test_a_redis_that_misbehaves_for_a_while_is_tried_again(wait: Wait, fault: str):
    job, extra = wait(fault=fault)
    assert job.function == "ingest_transcript"
    assert extra == {"progress": {"pct": "100"}, "ttl": 60}


def test_a_slow_connection_within_its_bound_is_waited_for(wait: Wait):
    job, _ = wait(fault="slow", io_timeout_s=10)
    assert job.function == "ingest_transcript"


def test_a_failed_job_is_returned_with_its_reason(wait: Wait):
    job, _ = wait(reply="transcription_failed")
    assert (job.function, job.args[1]) == ("transcription_failed", "audio_download_failed")


def test_no_return_job_fails_at_the_deadline(wait: Wait):
    with pytest.raises(pytest.fail.Exception, match="within 2 s: redis answers, no return job"):
        wait(reply=None, timeout_s=2)


def test_a_redis_that_never_comes_back_fails_at_the_deadline(wait: Wait):
    with pytest.raises(pytest.fail.Exception, match="within 4 s: redis unreachable"):
        wait(fault="gone", timeout_s=4)
