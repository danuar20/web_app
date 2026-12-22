import pytest
from app.services import live_monitoring_ingest
from app.services.live_monitoring_ingest import stage_dataset_rows, stage_dataset_postgres


@pytest.fixture(autouse=True)
def fake_execute_values(monkeypatch):
    def _execute_values(cursor, sql, rows, page_size=1000):
        cursor.connection.events.append(sql)
        cursor.rows = rows
    monkeypatch.setattr(live_monitoring_ingest, 'execute_values', _execute_values)




class Cursor:
    def __init__(self, connection):
        self.connection = connection
        self.encoding = 'UTF8'
        self.rows = []
    def execute(self, sql, args=None):
        self.connection.events.append(sql)
        if 'INSERT INTO livemon_temp' in sql:
            self.rows = args
    def executemany(self, sql, rows):
        self.connection.events.append(sql)
        self.rows = rows
    def fetchall(self):
        # A DB-transformed value must be what charts receive.
        row = list(self.rows[0])
        row[3] = 77.0
        return [tuple(row)]
    def close(self):
        pass


class Connection:
    def __init__(self):
        self.events = []
        self.cur = Cursor(self)
    def cursor(self):
        return self.cur
    def commit(self):
        self.events.append('COMMIT')
    def rollback(self):
        self.events.append('ROLLBACK')


def test_chart_samples_come_from_db_before_transaction_unlocks():
    data = {"meta": {"unique_rows": 1}, "timestamps": ["2026-12-10 00:00:00"], "sites": [], "cells": [{"name": "C", "site_id": "S", "ts_idx": [0], "cssr": [98]}]}
    conn = Connection()
    result = stage_dataset_postgres(data, ["one.xlsx"], conn)
    assert result['cells'][0]['cssr'] == [77.0]
    assert 'SELECT' in conn.events[-2]
    assert conn.events[-1] == 'COMMIT'
    assert 'pg_advisory_xact_lock' in conn.events[0]


def test_select_failure_rolls_back_replacement():
    conn = Connection()
    def broken():
        raise RuntimeError('readback failed')
    conn.cur.fetchall = broken
    data = {"meta": {}, "timestamps": ['t'], "sites": [], "cells": [{"name": "C", "site_id": "S", "ts_idx": [0], "cssr": [98]}]}
    with pytest.raises(RuntimeError):
        stage_dataset_postgres(data, [], conn)
    assert conn.events[-1] == 'ROLLBACK'
    assert 'COMMIT' not in conn.events


def test_stage_dataset_rows_flattens_normalized_cell_samples():
    data = {"meta": {"unique_rows": 1}, "timestamps": ["t"], "sites": [], "cells": [{"name": "C", "site_id": "S", "ts_idx": [0], "cssr": [98]}]}
    rows = stage_dataset_rows(data, ["one.xlsx", "two.xlsx"])
    assert len(rows) == 1
    assert rows[0][0:4] == ("C", "S", "t", 98)
    assert rows[0][-1] == ["one.xlsx", "two.xlsx"]
