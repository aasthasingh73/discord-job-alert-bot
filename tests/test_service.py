from datetime import timedelta

from conftest import test_registry, NOW, make_job, run
from jobbot.filters import build_query
from jobbot.service import JobService as StrictJobService

def JobService(sources):
    return StrictJobService(sources, test_registry())

from jobbot.sources.base import JobSource, SourceError

QUERY = build_query("software engineer", 3, 10, "India or remote", "both")


class StubSource(JobSource):
    def __init__(self, name, jobs=None, error=None):
        self.name, self.label = name, name
        self.jobs, self.error, self.fetches = jobs or [], error, 0

    async def fetch(self, query, window):
        self.fetches += 1
        if self.error:
            raise self.error
        return self.jobs


def job(source, job_id, **kw):
    return make_job(source=source, job_id=job_id, posted_at=NOW - timedelta(minutes=20), **kw)


def test_uncertain_cross_source_identity_is_not_falsely_merged():
    a = StubSource("a", [job("a", "1", company="Zeta")])
    b = StubSource("b", [job("b", "9", company="Zeta"), job("b", "10", company="Other")])
    result = run(JobService([a, b]).collect(QUERY, timedelta(hours=1), now=NOW))
    assert sorted(j.company for j in result.jobs) == ["Other", "Zeta", "Zeta"]
    assert result.ok_sources == {"a", "b"} and not result.errors


def test_a_failing_source_does_not_stop_the_others():
    good = StubSource("good", [job("good", "1")])
    bad = StubSource("bad", error=SourceError("bad", "blocked", blocked=True))
    result = run(JobService([good, bad]).collect(QUERY, timedelta(hours=1), now=NOW))
    assert [j.job_id for j in result.jobs] == ["1"]
    assert "bad" in result.errors and result.errors["bad"].blocked
    assert result.ok_sources == {"good"} and result.attempted == {"good", "bad"}


def test_unexpected_parser_crash_is_contained():
    class Crashing(StubSource):
        async def fetch(self, query, window):
            raise RuntimeError("html changed")

    result = run(JobService([Crashing("odd"), StubSource("ok", [job("ok", "1")])]).collect(
        QUERY, timedelta(hours=1), now=NOW))
    assert "odd" in result.errors and len(result.jobs) == 1


def test_results_and_errors_are_cached_between_calls():
    ok, bad = StubSource("ok", [job("ok", "1")]), StubSource("bad", error=SourceError("bad", "x"))
    service = JobService([ok, bad])
    for _ in range(3):
        run(service.collect(QUERY, timedelta(hours=1), now=NOW))
    assert ok.fetches == 1 and bad.fetches == 1


def test_newest_first_and_undated_last():
    older = job("a", "old", company="A")
    newer = make_job(source="a", job_id="new", company="B", posted_at=NOW - timedelta(minutes=2))
    undated = make_job(source="a", job_id="u", company="C", posted_at=None)
    src = StubSource("a", [undated, older, newer])
    result = run(JobService([src]).collect(QUERY, timedelta(hours=1), now=NOW))
    assert [j.job_id for j in result.jobs] == ["new", "old", "u"]


def test_search_can_leave_out_undated_sources():
    class Undated(StubSource):
        undated = True

    from jobbot.util import utcnow

    # search() uses the real clock, so the fresh job must be dated relative to it.
    fresh = make_job(source="dated", job_id="1", company="Fresh Co", posted_at=utcnow() - timedelta(minutes=20))
    dated = StubSource("dated", [fresh])
    undated = Undated("undated", [make_job(source="undated", job_id="9", company="Old Co", posted_at=None)])
    service = JobService([dated, undated])

    only_dated, _ = run(service.search(QUERY, timedelta(hours=1), include_undated=False))
    assert [j.company for j in only_dated] == ["Fresh Co"] and undated.fetches == 0

    both, _ = run(service.search(QUERY, timedelta(hours=1), include_undated=True))
    assert sorted(j.company for j in both) == ["Fresh Co", "Old Co"]


def test_large_classification_batches_allow_other_async_tasks():
    import asyncio

    async def check(service):
        candidates = [job('a', str(i)) for i in range(40)]
        ticks = []
        task = asyncio.create_task(service.final_jobs_async(candidates, QUERY, now=NOW))
        while not task.done():
            ticks.append(True)
            await asyncio.sleep(0)
        actual = await task
        assert actual == service.final_jobs(candidates, QUERY, now=NOW)
        assert len(ticks) > 2

    run(check(JobService([])))
