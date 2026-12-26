import pytest

from features.alert_store import AlertStore


def _event(event_id, alert_type="PPE_NO_HARDHAT", source="camera:0", ts=1_700_000_000.0,
           snapshot_url=None):
    event = {
        "event_id": event_id,
        "type": alert_type,
        "alert_type": alert_type,
        "source": source,
        "ts": ts,
        "class": "NO-Hardhat",
        "conf": 0.9,
    }
    if snapshot_url:
        event["snapshot_url"] = snapshot_url
    return event


def test_add_query_and_closure(tmp_path):
    store = AlertStore(tmp_path / "events.sqlite3")
    try:
        events = [
            _event("e1", ts=1_700_000_100.0),
            _event("e2", "ZONE_OUT", "camera:1", ts=1_700_000_200.0),
        ]
        assert store.add(events) == 2
        assert store.add(events) == 0

        result = store.query(limit=10, offset=0, type="ZONE_OUT")
        assert result["total"] == 1
        assert result["items"][0]["event_id"] == "e2"
        assert result["items"][0]["closure_status"] == "unprocessed"

        store.set_closure("e1", "closed", "张三", "已处理")
        closed = store.query(closure_status="closed")
        assert closed["total"] == 1
        assert closed["items"][0]["closure_operator"] == "张三"

        summary = store.summary()
        assert summary == {"unprocessed": 1, "processing": 0, "closed": 1, "total": 2}

        attached = store.attach_closures([{"event_id": "e1"}, {"event_id": "e2"}])
        assert attached[0]["closure_status"] == "closed"
        assert attached[1]["closure_status"] == "unprocessed"

        with pytest.raises(KeyError):
            store.set_closure("missing", "closed")
        with pytest.raises(ValueError):
            store.set_closure("e1", "bad-status")
    finally:
        store.close()


def test_query_time_range_validation(tmp_path):
    store = AlertStore(":memory:")
    try:
        store.add(_event("e1", ts=1_700_000_000.0))
        with pytest.raises(ValueError):
            store.query(start="not-a-date")
        with pytest.raises(ValueError):
            store.query(start=1_700_000_500.0, end=1_700_000_000.0)
        result = store.query(start=1_699_999_000.0, end=1_700_001_000.0)
        assert result["total"] == 1
    finally:
        store.close()


def test_import_closures_validates_and_keeps_existing(tmp_path):
    store = AlertStore(tmp_path / "events.sqlite3")
    try:
        store.add([_event("e1"), _event("e2")])
        store.set_closure("e1", "processing", "李四", "处理中")
        counts = store.import_closures([
            {"event_id": "e1", "status": "closed", "operator": "旧版", "note": ""},
            {"event_id": "e2", "status": "closed", "operator": "旧版", "note": "完成"},
            {"event_id": "missing", "status": "closed", "operator": "", "note": ""},
        ])
        assert counts == {"imported": 1, "skipped": 1, "missing": 1}
        assert store.query(type="", closure_status="processing")["total"] == 1
        assert store.query(type="", closure_status="closed")["total"] == 1
        with pytest.raises(ValueError):
            store.import_closures([{"event_id": "e1", "status": "bogus"}])
        with pytest.raises(ValueError):
            store.import_closures([{"event_id": "e1", "status": "closed", "operator": "x" * 41}])
    finally:
        store.close()


def test_prune_removes_old_alerts_and_returns_snapshots(tmp_path):
    store = AlertStore(tmp_path / "events.sqlite3")
    try:
        store.add([
            _event("old1", ts=100.0, snapshot_url="/evidence/" + "a" * 32 + ".jpg"),
            _event("old2", ts=150.0),
            _event("new", ts=500.0, snapshot_url="/evidence/" + "b" * 32 + ".jpg"),
        ])
        store.set_closure("old1", "closed", "ops", "done")
        result = store.prune(300.0)
        assert result["deleted"] == 2
        assert result["snapshot_urls"] == ["/evidence/" + "a" * 32 + ".jpg"]
        remaining = store.query(limit=10)["items"]
        assert [item["event_id"] for item in remaining] == ["new"]
        with pytest.raises(ValueError):
            store.prune("not-a-number")
    finally:
        store.close()
