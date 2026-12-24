"""The scheduler wrapper and the catch-up clock."""
import threading

import pytest

from anidash import db, jobs, scheduler


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(scheduler, "_active", set())
    monkeypatch.setattr(jobs, "RERUN", set())


def test_run_now_during_a_run_runs_once_more(monkeypatch):
    runs, started, go = [], threading.Event(), threading.Event()

    def poll_releases():
        runs.append(1)
        started.set()
        go.wait(5)
    monkeypatch.setattr(scheduler.sched, "get_job", lambda name: object())  # .modify() on it would fail the test
    t = threading.Thread(target=scheduler._guarded(poll_releases))
    t.start()
    started.wait(5)
    scheduler.run_now("poll_releases")  # Retry was pressed for an episode this run may be past already
    scheduler.run_now("poll_releases")
    go.set()
    t.join(5)
    assert len(runs) == 2 and not scheduler._active


@pytest.mark.parametrize("asleep, expect", [(0, []), (9 * 3600, ["catchup"])])
def test_wake_up_is_noticed_by_the_wall_clock(home, monkeypatch, asleep, expect):
    """Also on Windows, whose monotonic clock keeps running during sleep."""
    clock, did = [1e9], []
    waits = iter([False, True])

    def wait(period):
        clock[0] += period + asleep
        return next(waits)
    monkeypatch.setattr(scheduler, "_stop", type("E", (), {"wait": staticmethod(wait)}))
    monkeypatch.setattr(scheduler.time, "time", lambda: clock[0])
    monkeypatch.setattr(scheduler, "catchup", lambda: did.append("catchup"))
    scheduler._watchdog()
    assert did == expect


def test_a_missed_daily_job_is_tried_again_within_the_hour(home, monkeypatch):
    clock, did = [1e9], []
    left = [130]  # about an hour of 30 s ticks

    def wait(period):
        clock[0] += period
        left[0] -= 1
        return left[0] < 0
    monkeypatch.setattr(scheduler, "_stop", type("E", (), {"wait": staticmethod(wait)}))
    monkeypatch.setattr(scheduler.time, "time", lambda: clock[0])
    monkeypatch.setattr(scheduler, "run_now", did.append)
    monkeypatch.setattr(jobs, "last_run", lambda name: 1e9 - (26 if name == "sync_schedule" else 10) * 3600)
    db.set_settings({"setup_done": True})
    scheduler._watchdog()
    assert did == ["sync_schedule"]
