"""``etl``: load a dataset into a target table in batches.

Each batch is committed in its OWN transaction, like writes to a real external warehouse: a batch
survives even if the attempt later crashes. Re-running is safe because every insert is
``ON CONFLICT (job_id, batch_number) DO NOTHING``: an interrupted load resumes where it stopped,
and a duplicate delivery of the whole job loads nothing twice. This is "idempotent business
operation" made concrete.
"""

import hashlib
import math
from typing import Any

from sqlalchemy.dialects.postgresql import insert as pg_insert

from rescueai.db.models import EtlBatch
from rescueai.jobs.context import JobContext
from rescueai.jobs.simulation import simulate_work, spec_of
from rescueai.schemas.job_payloads import EtlPayload

MAX_BATCHES = 40


def _total_rows(source_dataset: str) -> int:
    # Deterministic "dataset size" so reruns see the same data.
    return 1_000 + int(hashlib.sha256(source_dataset.encode()).hexdigest()[:6], 16) % 9_000


def run(ctx: JobContext) -> dict[str, Any]:
    payload = EtlPayload.model_validate(ctx.payload)
    spec = spec_of(ctx.payload)
    total = _total_rows(payload.source_dataset)
    batches = min(MAX_BATCHES, math.ceil(total / payload.batch_size))
    per_batch = math.ceil(total / batches)
    # Failures are injected half-way, AFTER some batches are committed, to exercise resume.
    fail_after = batches // 2
    loaded = skipped = 0

    for number in range(1, batches + 1):
        ctx.checkpoint()
        if number == fail_after + 1:
            simulate_work(ctx, spec, default_ms=50)
        rows = min(per_batch, total - per_batch * (number - 1))
        with ctx.session_factory() as session, session.begin():
            inserted = session.execute(
                pg_insert(EtlBatch)
                .values(
                    job_id=ctx.job_id,
                    batch_number=number,
                    row_count=rows,
                    attempt_number=ctx.attempt_number,
                )
                .on_conflict_do_nothing(index_elements=[EtlBatch.job_id, EtlBatch.batch_number])
                .returning(EtlBatch.batch_number)
            ).first()
        if inserted is None:
            skipped += 1
        else:
            loaded += 1

    return {
        "source_dataset": payload.source_dataset,
        "target_table": payload.target_table,
        "rows": total,
        "batches": batches,
        "batches_loaded_this_attempt": loaded,
        "batches_already_loaded": skipped,
    }
