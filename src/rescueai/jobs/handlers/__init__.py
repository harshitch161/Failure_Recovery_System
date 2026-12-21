"""Job handler registry: job type -> handler function."""

from collections.abc import Callable
from typing import Any

from rescueai.db.enums import JobType
from rescueai.jobs.context import JobContext
from rescueai.jobs.handlers import api_call, etl, report

Handler = Callable[[JobContext], dict[str, Any]]

HANDLERS: dict[JobType, Handler] = {
    JobType.API_CALL: api_call.run,
    JobType.ETL: etl.run,
    JobType.REPORT: report.run,
}
