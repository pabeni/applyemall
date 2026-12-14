from applyemall.models import Series
from applyemall.queue.store import QueueEntry, Store
from applyemall.sources.suie import parse_html


def test_queue_crud(tmp_path, fixture_html):
    st = Store(tmp_path / "db.sqlite")
    series = parse_html(fixture_html).series
    a = st.add(QueueEntry.for_series(series[0], "net"))
    b = st.add(QueueEntry.for_series(series[1], "net"))
    assert a.position < b.position
    assert [e.series_id for e in st.list()] == [a.series_id, b.series_id]
    st.update(a.series_id, state="ready", head_sha="abc")
    assert st.get(a.series_id).head_sha == "abc"
    assert [e.series_id for e in st.list(states=("ready",))] == [a.series_id]
    assert st.get(a.series_id).series.id == series[0].id
    st.delete(a.series_id)
    assert st.get(a.series_id) is None
    st.log_action(1, "x", "detail", ok=False, dry_run=True)
    assert st.actions()[0]["action"] == "x"
    st.mark_handled(5, "not-applicable")
    assert st.handled_ids() == {5}
    st.close()
    st2 = Store(tmp_path / "db.sqlite")
    assert [e.series_id for e in st2.list()] == [b.series_id]
