"""The job store under concurrent use, and after a failed write."""

from __future__ import annotations

import sqlite3
import threading

import pytest

from utils import job_store
from utils.job_store import get_job, upsert_job


def test_many_threads_write_and_read():
    job_store.init_jobs_db()
    errors = []

    def worker(n: int) -> None:
        try:
            for i in range(40):
                upsert_job(f"js-{n}", status="processing", message=f"step {i}", progress=i)
                assert get_job(f"js-{n}")["progress"] == i
        except Exception as e:  # pragma: no cover - reported below
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not errors
    assert all(not t.is_alive() for t in threads)
    assert get_job("js-3")["message"] == "step 39"


def test_a_failed_write_does_not_hold_the_lock(monkeypatch):
    job_store.init_jobs_db()
    upsert_job("js-ok", status="queued", message="first")
    conn = job_store._db()
    with pytest.raises(sqlite3.Error):
        with conn:
            conn.execute("UPDATE download_jobs SET message = 'half' WHERE job_id = 'js-ok'")
            conn.execute("INSERT INTO no_such_table VALUES (1)")
    assert not conn.in_transaction
    assert get_job("js-ok")["message"] == "first"

    # Another thread can still write straight away
    done = []
    t = threading.Thread(target=lambda: done.append(upsert_job("js-ok", status="completed", message="second")))
    t.start()
    t.join(timeout=10)
    assert done and get_job("js-ok")["message"] == "second"
