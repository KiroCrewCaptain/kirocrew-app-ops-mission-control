"""Each lock closes its descriptor when the gateway's ``file_lock`` raises ``OSError``."""

from __future__ import annotations

import contextlib
import os
import sys
from pathlib import Path

import pytest

from backend import ledger, policy_store, providers, secrets, store

LOCK_NAMES = ["ledger", "index", "policy", "config", "secret"]


def _make(name: str, tmp_path: Path):
    if name == "ledger":
        return ledger._LedgerLock()
    if name == "index":
        return store._IndexLock()
    if name == "policy":
        return policy_store._PolicyLock()
    if name == "config":
        return providers._ConfigLock()
    return secrets._SecretLock(tmp_path / "secrets" / "secrets.json")


@pytest.fixture
def opened(monkeypatch):
    """Records (path, fd) for every lock file the locks open."""
    from kiro_crew.apps import backend_sdk

    seen: list[tuple[str, int]] = []
    real = backend_sdk.open_lock_file

    @contextlib.contextmanager
    def spy(path, **kwargs):
        with real(path, **kwargs) as fd:
            seen.append((str(path), fd))
            yield fd

    monkeypatch.setattr(backend_sdk, "open_lock_file", spy)
    return seen


def _is_open(fd: int) -> bool:
    try:
        os.fstat(fd)
    except OSError:
        return False
    return True


@pytest.mark.asyncio
@pytest.mark.parametrize("name", LOCK_NAMES)
async def test_successful_lock_closes_fd_on_exit(name, tmp_path, opened):
    lock = _make(name, tmp_path)
    with lock:
        assert _is_open(opened[-1][1])
    assert lock._held is None
    assert not _is_open(opened[-1][1])


@pytest.mark.asyncio
@pytest.mark.parametrize("name", LOCK_NAMES)
async def test_failed_acquire_closes_fd_and_reraises(name, tmp_path, opened):
    with _make(name, tmp_path):
        contender = _make(name, tmp_path)
        try:
            with pytest.raises(OSError):
                contender.__enter__()
            fd = opened[-1][1]
            assert contender._held is None
            assert not _is_open(fd)
        finally:
            with contextlib.suppress(OSError):
                os.close(opened[-1][1])


@pytest.mark.asyncio
@pytest.mark.parametrize("name", LOCK_NAMES)
async def test_lock_is_usable_after_a_failed_acquire(name, tmp_path, opened):
    failed_fd = None
    try:
        with _make(name, tmp_path):
            with pytest.raises(OSError):
                _make(name, tmp_path).__enter__()
            failed_fd = opened[-1][1]
        with _make(name, tmp_path) as lock:
            assert lock._held is not None
    finally:
        if failed_fd is not None:
            with contextlib.suppress(OSError):
                os.close(failed_fd)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows refuses to delete a file with an open handle")
@pytest.mark.asyncio
@pytest.mark.parametrize("name", LOCK_NAMES)
async def test_lock_file_can_be_deleted_after_a_failed_acquire(name, tmp_path, opened):
    with _make(name, tmp_path):
        with pytest.raises(OSError):
            _make(name, tmp_path).__enter__()
        path = opened[-1][0]
    try:
        os.remove(path)
    finally:
        with contextlib.suppress(OSError):
            os.close(opened[-1][1])
    assert not os.path.exists(path)
