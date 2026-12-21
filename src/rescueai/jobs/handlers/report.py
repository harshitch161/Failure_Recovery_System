"""``report``: aggregate job statistics from PostgreSQL into a JSON or CSV report.

Read-only, so naturally idempotent; the result is stored once per job (``job_results``)."""

import csv
import io
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select

from rescueai.db.models import Job, JobAttempt
from rescueai.jobs.context import JobContext
from rescueai.jobs.simulation import simulate_work, spec_of
from rescueai.schemas.job_payloads import ReportPayload


def run(ctx: JobContext) -> dict[str, Any]:
    payload = ReportPayload.model_validate(ctx.payload)
    simulate_work(ctx, spec_of(ctx.payload))
    since = datetime.now(UTC) - timedelta(days=payload.period_days)

    rows: Sequence[Any]
    with ctx.session_factory() as session:
        if payload.report_type == "failure_summary":
            rows = session.execute(
                select(JobAttempt.error_type, func.count())
                .where(JobAttempt.started_at >= since, JobAttempt.error_type.is_not(None))
                .group_by(JobAttempt.error_type)
                .order_by(func.count().desc())
            ).all()
            header = ["error_type", "count"]
        else:  # daily_summary / job_stats
            rows = session.execute(
                select(Job.status, func.count())
                .where(Job.created_at >= since)
                .group_by(Job.status)
                .order_by(Job.status)
            ).all()
            header = ["status", "count"]
    data = [[str(key), int(value)] for key, value in rows]

    result: dict[str, Any] = {
        "report_type": payload.report_type,
        "period_days": payload.period_days,
        "generated_at": datetime.now(UTC).isoformat(),
    }
    if payload.output_format == "csv":
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(header)
        writer.writerows(data)
        result["content"] = buffer.getvalue()
    else:
        result["rows"] = [dict(zip(header, row, strict=True)) for row in data]
    return result
