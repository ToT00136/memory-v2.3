# Historical event-date repair

Opening `MemoryStore` does not repair historical event dates. New writes still
derive dates from their supporting source records. Historical rows can be
inspected and repaired explicitly with the local maintenance API or CLI.

From the repository root, inspect an existing, initialized database:

```sh
python3 scripts/repair-event-dates.py --db /path/to/memory.sqlite3
```

The default is a dry-run. The CLI opens SQLite in read-only mode, does not create
a database or initialize its schema, and prints JSON. Each `items` entry lists
the affected `memoryId` and the `before` / `after` values of `precision`,
`eventStart`, `eventEnd`, and derived claim `timeContext`. `affectedCount` counts
the proposed changes; `appliedCount` is zero in a dry-run.

Apply the repairs explicitly:

```sh
python3 scripts/repair-event-dates.py --db /path/to/memory.sqlite3 --apply
```

Apply recomputes the report against the current database and writes all changes
in one SQLite transaction. Repeating it after a successful repair reports no
affected rows. The Python API has the same default and report:

```python
report = store.repair_unknown_event_dates()            # dry-run
applied = store.repair_unknown_event_dates(apply=True)  # explicit write
```

`store.dry_run_event_date_repairs()` is an explicitly named report-only alias.
The compatibility method `_repair_unknown_event_dates(dry_run=True)` also
defaults to reporting. Use the public API for new callers. These are local
maintenance interfaces, separate from the HTTP service routes.

The repair clears relative event bounds that older writers anchored to an
unknown observation time, together with derived claim time context. It retains
the original phrase, event status, source text and roles, observation time,
canonical memory IDs and other memory fields. Absolute dates are preserved. An
equally timed known source prevents repair if its saved calendar anchor supports
the stored date, or its historical anchor is unavailable. The report follows
these conservative existing rules; it does not reconstruct missing dates or
infer new calendar anchors.

## Relative expression contract

`TemporalMemory` resolves relative dates using each literal supporting source's
saved `anchor_date`, rather than the maintenance run date or the server's current
calendar date. A known observation timestamp can supply a calendar anchor only
with an explicitly usable timezone. The saved anchor takes precedence. Sources
marked `time_unknown` cannot supply either anchor, even when their stored
timestamp or anchor field contains a value; recognized relative expressions then
retain `precision: "unknown"` and null event bounds. Absolute calendar dates do
not need an observation anchor.

| Expression | Interval and precision |
| --- | --- |
| `昨天`, `前天`, `大前天` | Anchor minus one, two, or three calendar days; `day` |
| `上周`, `上个星期`, `上礼拜` | Previous calendar week's Monday through Sunday; `week` |
| A previous-week expression plus weekday, e.g. `上周三` | That weekday of the previous calendar week; `day` |
| `上个月` | First through last day of the previous calendar month; `month` |
| `去年`, `前年` | January 1 through December 31, one or two calendar years before the anchor; `year` |
| `上半年` | January 1 through June 30 of the anchor's calendar year; `half_year` |

`去年` and `前年` can also qualify a half-year, month, or day. For example,
with anchor `2026-01-01`, `去年上半年` spans `2025-01-01` through `2025-06-30`,
`去年2月` spans `2025-02-01` through `2025-02-28`, and `前年2月3日` identifies
`2024-02-03`. The narrower expression determines the precision; an invalid
calendar date does not fall back to a whole-year interval.
Unsupported year qualifiers on `上半年` remain unresolved instead of silently
using the anchor's year.

Weeks start on **Monday**, including when the anchor is Sunday. For example,
an anchor of `2026-01-01` resolves `上周` to `2025-12-22` through `2025-12-28`,
and `上周三` to `2025-12-24`. Calendar arithmetic handles month and year
rollover and leap years; it does not estimate fixed 30-day months or 365-day
years. `上半年` names a calendar half-year, not the preceding six months.

The historical repair recognizes these relative expressions as well as the
previously supported day/month expressions. It clears dates improperly anchored
to unknown source times under the same conservative source-support checks
described above. An already unresolved row needs no repair. The report and
explicit apply modes do not fill missing dates, recalculate known dates, or
change raw sources. Node's `MemoryTime.mjs` formats observation-time labels;
event-date resolution remains in the Python core.
