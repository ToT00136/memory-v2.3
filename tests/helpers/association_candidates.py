from __future__ import annotations

import re


class _RecordingCursor:
    def __init__(self, cursor, recorder, candidate_query):
        self._cursor = cursor
        self._recorder = recorder
        self._candidate_query = candidate_query

    def __iter__(self):
        return iter(self._cursor)

    def __next__(self):
        return next(self._cursor)

    def fetchall(self):
        rows = self._cursor.fetchall()
        if self._candidate_query:
            projected = [dict(row) for row in rows]
            self._recorder.rows.extend(projected)
            self._recorder.ids.update(
                row["id"] for row in projected if isinstance(row.get("id"), str)
            )
        return rows

    def __getattr__(self, name):
        return getattr(self._cursor, name)


class _RecordingConnection:
    _CANDIDATE_SQL = re.compile(r"\bm\.id\s+NOT\s+IN\s*\(", re.I)

    def __init__(self, connection, recorder):
        self._connection = connection
        self._recorder = recorder

    def execute(self, sql, parameters=()):
        text = str(sql)
        candidate_query = (
            self._CANDIDATE_SQL.search(text) is not None
            and "JOIN episode_facts" in text
            and "JOIN episodes" in text
        )
        cursor = self._connection.execute(sql, parameters)
        return _RecordingCursor(cursor, self._recorder, candidate_query)

    def __getattr__(self, name):
        return getattr(self._connection, name)


class CandidateReadRecorder:
    """Observe rows returned by AssociationRecall's bounded candidate SELECT.

    It forwards SQL to the same SQLite connection and records fetchall results;
    it issues no extra SQL and leaves cursor/connection behavior delegated.
    """

    def __init__(self, store):
        self.store = store
        self.rows = []
        self.ids = set()
        self._connection = None
        self._proxy = None

    def __enter__(self):
        self._connection = self.store._db
        self._proxy = _RecordingConnection(self._connection, self)
        self.store._db = self._proxy
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.store._db = self._connection
        self._proxy = None
        self._connection = None
        return False
