import json

import pytest

from applyemall.config import SuieCfg
from applyemall.sources.suie import SuieError, filter_series, parse_html


def test_parse_fixture(fixture_html):
    snap = parse_html(fixture_html)
    assert len(snap.series) == 5
    assert snap.generated_at.startswith("2026-12-14T16:10")
    s = next(s for s in snap.series if s.id == 1235019)
    assert len(s.patches) == 3
    assert s.tree == "net"
    assert s.patches[0].id == 15064749
    assert s.checks_badge().startswith("✓")
    assert s.other_fields() == {}


def test_default_filter_and_sort(fixture_html):
    snap = parse_html(fixture_html)
    got = filter_series(snap.series, SuieCfg())
    # new, netdev-delegated, active only; lowest score first
    assert [s.id for s in got] == [1235026, 1235019]


def test_filter_options(fixture_html):
    snap = parse_html(fixture_html)
    cfg = SuieCfg(states=["new"], delegates=[], show_inactive=False)
    assert {s.id for s in filter_series(snap.series, cfg)} == {1235026, 1235019, 1234227}
    assert [s.id for s in filter_series(snap.series, cfg, exclude={1235026, 1234227})] == [1235019]
    assert [s.id for s in filter_series(snap.series, cfg, text="zerocopy")] == [1235019]
    cfg = SuieCfg(states=[], delegates=[], show_inactive=True)
    assert len(filter_series(snap.series, cfg)) == 5


def test_unknown_fields_are_kept(fixture_html):
    snap = parse_html(fixture_html)
    raw = dict(snap.series[0].raw, brand_new_field=[1, 2])
    html = "x\n        const seriesData = " + json.dumps([raw]) + ";\ny"
    s = parse_html(html).series[0]
    assert s.other_fields() == {"brand_new_field": [1, 2]}


def test_bad_page():
    with pytest.raises(SuieError):
        parse_html("<html>nothing here</html>")
