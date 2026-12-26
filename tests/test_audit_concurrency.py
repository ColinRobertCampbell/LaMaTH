"""Concurrent requests must not lose audit records (Phase 1c).

auditchain assigns a record's sequence number before inserting it. Appended concurrently
(the browser fires several /api/evaluate calls at once), all but one collided on
audit_records.seq; _append_audit only logged the failure, so the records were silently lost.
"""
import asyncio

from auditchain import AuditLog, SqliteBackend

from calcbook.api import app as app_module


async def _run(tmp_path, n):
    log = AuditLog(SqliteBackend(str(tmp_path / "audit.sqlite")))
    app_module.audit_log = log
    try:
        await asyncio.gather(*[app_module._append_audit("t", "evaluate", f"s{i}", {"i": i})
                               for i in range(n)])
        return await log.verify()
    finally:
        app_module.audit_log = None


def test_twenty_concurrent_appends_are_all_recorded_and_the_chain_verifies(tmp_path):
    result = asyncio.run(_run(tmp_path, 20))
    assert "20 record(s) verified" in str(result), str(result)


def test_the_lock_is_per_event_loop_so_sequential_runs_do_not_share_it(tmp_path):
    for k in range(2):
        d = tmp_path / str(k)
        d.mkdir()
        assert "5 record(s) verified" in str(asyncio.run(_run(d, 5)))
