from conftest import run
from jobbot.store import MemoryBackend, Store


def make_store():
    backend = MemoryBackend()
    store = Store(backend)
    run(store.start())
    return store, backend


def add(store, **kw):
    args = dict(
        guild_id=1, channel_id=10, role="software engineer", yoe_min=3, yoe_max=10,
        location="India", workplace="both", notify_role_id=None, created_by=5,
    )
    args.update(kw)
    return run(store.add_watch(**args))


def test_watch_lifecycle_reads_do_not_hit_the_database():
    store, backend = make_store()
    watch = add(store)
    assert watch.id == 1 and watch.query.roles == ("software engineer",)
    ops = backend.ops
    for _ in range(50):
        store.watches_for_channel(10)
        store.enabled_watches()
        store.watch_count(guild_id=1)
    assert backend.ops == ops

    run(store.set_enabled(watch.id, False))
    assert store.enabled_watches() == []
    run(store.set_enabled(watch.id, True))
    assert len(store.enabled_watches()) == 1
    assert run(store.remove_watch(watch.id)) is True
    assert run(store.remove_watch(watch.id)) is False


def test_mark_seen_is_one_statement_and_idempotent():
    store, backend = make_store()
    before = backend.ops
    run(store.mark_seen(10, [f"fake:{i}" for i in range(40)]))
    assert backend.ops == before + 1
    run(store.mark_seen(10, [f"fake:{i}" for i in range(40)]))
    assert backend.ops == before + 1  # nothing new, nothing written
    assert store.is_seen(10, "fake:3") and not store.is_seen(11, "fake:3")


def test_state_survives_a_restart():
    store, backend = make_store()
    watch = add(store, notify_role_id=99)
    run(store.mark_seen(10, ["fake:1"]))
    run(store.add_baselines([(watch.id, "instahyre")]))
    status = store.status("linkedin")
    status.consecutive_failures = 2
    run(store.save_statuses(["linkedin"]))

    reloaded = Store(backend)
    run(reloaded.start())
    assert [w.id for w in reloaded.all_watches()] == [watch.id]
    assert reloaded.get_watch(watch.id).notify_role_id == 99
    assert reloaded.is_seen(10, "fake:1")
    assert reloaded.has_baseline(watch.id, "instahyre")
    assert reloaded.status("linkedin").consecutive_failures == 2


def test_removing_a_watch_forgets_its_baselines():
    store, backend = make_store()
    watch = add(store)
    run(store.add_baselines([(watch.id, "instahyre")]))
    run(store.remove_watch(watch.id))
    assert not store.has_baseline(watch.id, "instahyre")
