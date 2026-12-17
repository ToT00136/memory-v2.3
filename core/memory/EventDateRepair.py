"""Explicit, offline repair of relative dates anchored to unknown source times.

Relative phrase recognition is shared with TemporalMemory, including Chinese
day, week (and weekday), month, year and half-year expressions. Maintenance
never recomputes a historical date from the current date or the machine zone.
"""
from core.memory.TemporalMemory import TemporalMemory


def repair_unknown_event_dates(db, *, apply=False):
    """Return a deterministic before/after report, optionally applying it atomically.

    The connection must use sqlite3.Row and have no pending transaction. A
    read-only connection is sufficient for the default dry-run.

    Only concrete intervals attributable to an unknown-time source are cleared;
    an equally timed known source can still support the historical interval.
    """
    if type(apply) is not bool:
        raise ValueError("apply must be a boolean")
    if db.in_transaction:
        raise RuntimeError("date repair requires a connection without a pending transaction")
    db.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
    try:
        rows = db.execute(
            "SELECT DISTINCT mt.memory_id,mt.time_text,mt.precision,mt.event_start,mt.event_end,"
            "mc.time_context FROM memory_time mt "
            "JOIN memories m ON m.id=mt.memory_id "
            "JOIN sources s ON s.memory_id=m.id AND s.account=m.account AND s.chat=m.chat AND s.subject_id=m.subject_id "
            "JOIN source_records sr ON sr.account=s.account AND sr.chat=s.chat AND sr.subject_id=s.subject_id AND sr.source_id=s.source_id "
            "LEFT JOIN memory_claims mc ON mc.memory_id=mt.memory_id "
            "WHERE (mt.event_start IS NOT NULL OR mt.event_end IS NOT NULL) "
            "AND sr.time_unknown=1 AND sr.observed_at=mt.observed_at "
            "AND instr(lower(sr.text),lower(mt.time_text))>0 ORDER BY mt.memory_id").fetchall()
        changes = []
        for row in rows:
            # Use the same unknown-time recognition as ingestion. In particular,
            # new relative expressions need no separate maintenance allowlist.
            unresolved = TemporalMemory.parse(row["time_text"], time_unknown=True)
            if not unresolved or unresolved["precision"] != "unknown":
                continue
            known = db.execute(
                "SELECT sr.* FROM sources s JOIN source_records sr ON sr.account=s.account AND sr.chat=s.chat "
                "AND sr.subject_id=s.subject_id AND sr.source_id=s.source_id "
                "JOIN memory_time mt ON mt.memory_id=s.memory_id "
                "WHERE s.memory_id=? AND sr.time_unknown=0 AND sr.observed_at=mt.observed_at "
                "AND instr(lower(sr.text),lower(mt.time_text))>0", (row["memory_id"],)).fetchall()
            # Historical rows do not identify which equally timed source supplied
            # the anchor. Preserve dates also supported by known observation time.
            supported = False
            for record in known:
                period = TemporalMemory.parse(row["time_text"], anchor_date=record["anchor_date"])
                if record["anchor_date"] is None or (period and
                        (period["eventStart"], period["eventEnd"]) == (row["event_start"], row["event_end"])):
                    supported = True
            if supported:
                continue
            changes.append({
                "memoryId": row["memory_id"],
                "before": {"precision": row["precision"], "eventStart": row["event_start"],
                           "eventEnd": row["event_end"], "timeContext": row["time_context"]},
                "after": {"precision": "unknown", "eventStart": None,
                          "eventEnd": None, "timeContext": None},
            })
        if apply:
            for change in changes:
                db.execute("UPDATE memory_time SET precision='unknown',event_start=NULL,event_end=NULL WHERE memory_id=?",
                           (change["memoryId"],))
                db.execute("UPDATE memory_claims SET time_context=NULL WHERE memory_id=?", (change["memoryId"],))
        db.commit()
        return {"ok": True, "dryRun": not apply, "affectedCount": len(changes),
                "appliedCount": len(changes) if apply else 0, "items": changes}
    except BaseException:
        db.rollback()
        raise
