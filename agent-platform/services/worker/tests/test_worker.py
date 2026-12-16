import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from worker import JOB_DURATION, JOBS_PROCESSED, QUEUE_DEPTH, REDIS_UP, Settings, State, Worker  # noqa: E402


class FakeRedis:
    def __init__(self, jobs=None, depth=0, broken=False):
        self.jobs = list(jobs or [])
        self.depth = depth
        self.broken = broken
        self.hincrs = []
        self.sets = []

    async def blpop(self, key, timeout=2):
        if self.broken:
            raise ConnectionError("redis is down")
        if not self.jobs:
            return None
        return (key, self.jobs.pop(0))

    async def llen(self, key):
        return self.depth

    async def set(self, key, value, ex=None):
        self.sets.append((key, value, ex))
        return True

    async def hincrby(self, key, field, amount):
        self.hincrs.append((key, field, amount))
        return amount


def settings(**over):
    base = dict(redis_url="redis://test/0", process_ms=1, error_rate=0.0)
    base.update(over)
    return Settings(**base)


def test_tick_processes_one_job_and_updates_depth():
    fake = FakeRedis(jobs=["job-1"], depth=3)
    state = State()
    worker = Worker(settings(), fake, state)
    outcome = asyncio.run(worker.tick())
    assert outcome == "success"
    assert state.processed == 1
    assert fake.hincrs == [("worker:stats", "processed", 1)]
    assert QUEUE_DEPTH._value.get() == 3.0
    assert REDIS_UP._value.get() == 1.0


def test_tick_on_empty_queue_is_not_a_failure():
    fake = FakeRedis(jobs=[], depth=0)
    state = State()
    worker = Worker(settings(), fake, state)
    assert asyncio.run(worker.tick()) is None
    assert state.failures == 0


def test_redis_failure_marks_the_worker_unready():
    fake = FakeRedis(broken=True)
    state = State()
    worker = Worker(settings(), fake, state)
    assert asyncio.run(worker.tick()) is None
    assert state.redis_ok is False
    assert REDIS_UP._value.get() == 0.0


def test_failed_job_counts_as_error():
    fake = FakeRedis(jobs=["job-2"])
    state = State()
    worker = Worker(settings(error_rate=1.0), fake, state)
    assert asyncio.run(worker.tick()) == "error"
    assert state.failures == 1
    assert fake.hincrs == []


def test_every_tick_writes_a_heartbeat_with_a_ttl():
    fake = FakeRedis(jobs=[], depth=0)
    worker = Worker(settings(), fake, State())
    asyncio.run(worker.tick())
    key, value, ex = fake.sets[0]
    assert key == "worker:heartbeat"
    assert isinstance(value, int) and value > 0
    # The TTL is what makes a dead worker visible without a cleanup job.
    assert ex == 30


def test_a_redis_failure_writes_no_heartbeat():
    fake = FakeRedis(broken=True)
    asyncio.run(Worker(settings(), fake, State()).tick())
    assert fake.sets == []


def test_metrics_are_registered():
    for metric in (JOBS_PROCESSED, JOB_DURATION, QUEUE_DEPTH, REDIS_UP):
        assert metric._name
