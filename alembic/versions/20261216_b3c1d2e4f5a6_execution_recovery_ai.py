"""execution, recovery and AI analysis

* jobs: a trigger enforcing the state machine (and a monotonic attempt_count), plus partial
  indexes for the dispatcher's scans (due retries, stale RUNNING, stale QUEUED).
* recovery_actions: new action type REDISPATCHED.
* failure_analyses: machine-readable recommendation, fallback reason, request idempotency key,
  outcome tracking (action_attempted / job_recovered) and human feedback.
* job_results, etl_batches: idempotent business output of the sample jobs.

The transition list below is a frozen copy of ``rescueai.recovery.state_machine``; a test fails
if the two ever disagree. (Migrations must not import application code that may change later.)

Revision ID: b3c1d2e4f5a6
Revises: 7ae8b6bcad33
Create Date: 2026-12-16 10:00:00+00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b3c1d2e4f5a6"
down_revision: str | Sequence[str] | None = "7ae8b6bcad33"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TRANSITIONS_SQL = (
    "('DEAD_LETTER','PENDING'), ('FAILED','PENDING'), ('PENDING','CANCELLED'), "
    "('PENDING','QUEUED'), ('PENDING','RUNNING'), ('QUEUED','CANCELLED'), ('QUEUED','PENDING'), "
    "('QUEUED','RUNNING'), ('RETRY_SCHEDULED','CANCELLED'), ('RETRY_SCHEDULED','PENDING'), "
    "('RUNNING','CANCELLED'), ('RUNNING','DEAD_LETTER'), ('RUNNING','FAILED'), "
    "('RUNNING','RETRY_SCHEDULED'), ('RUNNING','SUCCEEDED')"
)

OLD_ACTIONS = (
    "'RETRY_SCHEDULED', 'DEAD_LETTERED', 'MARKED_FAILED', 'MANUAL_RETRY', 'CANCEL_REQUESTED', "
    "'CANCELLED', 'INTERRUPTED_RECOVERED'"
)
NEW_ACTIONS = OLD_ACTIONS + ", 'REDISPATCHED'"
RECOMMENDED_ACTIONS = (
    "'retry', 'retry_later', 'fix_input_and_resubmit', 'check_dependency', 'fix_configuration', "
    "'escalate_to_human', 'no_action'"
)


def upgrade() -> None:
    # ------------------------------------------------------------ recovery_actions
    op.drop_constraint(
        op.f("ck_recovery_actions_action_type_valid"), "recovery_actions", type_="check"
    )
    op.create_check_constraint(
        op.f("ck_recovery_actions_action_type_valid"),
        "recovery_actions",
        f"action_type IN ({NEW_ACTIONS})",
    )

    # ------------------------------------------------------------ failure_analyses
    op.add_column(
        "failure_analyses",
        sa.Column(
            "recommended_action_code",
            sa.String(length=40),
            server_default=sa.text("'escalate_to_human'"),
            nullable=False,
        ),
    )
    op.add_column("failure_analyses", sa.Column("fallback_reason", sa.String(64), nullable=True))
    op.add_column("failure_analyses", sa.Column("request_id", sa.UUID(), nullable=True))
    op.add_column(
        "failure_analyses",
        sa.Column(
            "action_attempted", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
    )
    op.add_column("failure_analyses", sa.Column("job_recovered", sa.Boolean(), nullable=True))
    op.add_column("failure_analyses", sa.Column("feedback_rating", sa.String(16), nullable=True))
    op.add_column("failure_analyses", sa.Column("feedback_comment", sa.Text(), nullable=True))
    op.add_column("failure_analyses", sa.Column("feedback_by", sa.String(128), nullable=True))
    op.add_column(
        "failure_analyses",
        sa.Column("feedback_at", sa.DateTime(timezone=True), nullable=True),
    )
    # Rows written before this migration (if any) were fallbacks without a recorded reason.
    op.execute(
        "UPDATE failure_analyses SET fallback_reason = 'unspecified' "
        "WHERE source = 'fallback' AND fallback_reason IS NULL"
    )
    op.create_unique_constraint(
        op.f("uq_failure_analyses_request_id"), "failure_analyses", ["request_id"]
    )
    op.create_check_constraint(
        op.f("ck_failure_analyses_recommended_action_code_valid"),
        "failure_analyses",
        f"recommended_action_code IN ({RECOMMENDED_ACTIONS})",
    )
    op.create_check_constraint(
        op.f("ck_failure_analyses_feedback_rating_valid"),
        "failure_analyses",
        "feedback_rating IN ('helpful', 'not_helpful', 'incorrect')",
    )
    op.create_check_constraint(
        op.f("ck_failure_analyses_feedback_complete"),
        "failure_analyses",
        "(feedback_rating IS NULL) = (feedback_at IS NULL)",
    )
    op.create_check_constraint(
        op.f("ck_failure_analyses_feedback_comment_length"),
        "failure_analyses",
        "feedback_comment IS NULL OR char_length(feedback_comment) <= 2000",
    )
    op.create_check_constraint(
        op.f("ck_failure_analyses_fallback_has_reason"),
        "failure_analyses",
        "source <> 'fallback' OR fallback_reason IS NOT NULL",
    )

    # ------------------------------------------------------------ job_results / etl_batches
    op.create_table(
        "job_results",
        sa.Column("job_id", sa.UUID(), nullable=False),
        sa.Column("attempt_id", sa.UUID(), nullable=True),
        sa.Column("result", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "jsonb_typeof(result) = 'object'", name=op.f("ck_job_results_result_is_object")
        ),
        sa.ForeignKeyConstraint(
            ["attempt_id"],
            ["job_attempts.id"],
            name=op.f("fk_job_results_attempt_id_job_attempts"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["job_id"], ["jobs.id"], name=op.f("fk_job_results_job_id_jobs"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("job_id", name=op.f("pk_job_results")),
    )
    op.create_table(
        "etl_batches",
        sa.Column("job_id", sa.UUID(), nullable=False),
        sa.Column("batch_number", sa.Integer(), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column(
            "loaded_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("batch_number >= 1", name=op.f("ck_etl_batches_batch_number_positive")),
        sa.CheckConstraint("row_count >= 0", name=op.f("ck_etl_batches_row_count_non_negative")),
        sa.ForeignKeyConstraint(
            ["job_id"], ["jobs.id"], name=op.f("fk_etl_batches_job_id_jobs"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("job_id", "batch_number", name=op.f("pk_etl_batches")),
    )

    # ------------------------------------------------------------ indexes
    op.create_index(
        "ix_jobs_retry_due",
        "jobs",
        ["next_retry_at"],
        postgresql_where=sa.text("status = 'RETRY_SCHEDULED'"),
    )
    op.create_index(
        "ix_jobs_running_heartbeat",
        "jobs",
        ["heartbeat_at"],
        postgresql_where=sa.text("status = 'RUNNING'"),
    )
    op.create_index(
        "ix_jobs_queued_updated_at",
        "jobs",
        ["updated_at"],
        postgresql_where=sa.text("status = 'QUEUED'"),
    )
    op.create_index(
        "ix_outbox_events_aggregate",
        "outbox_events",
        ["aggregate_id", "event_type", "created_at"],
    )

    # ------------------------------------------------------------ state machine trigger
    op.execute(
        f"""
        CREATE FUNCTION jobs_enforce_state_machine() RETURNS trigger AS $$
        BEGIN
            IF NEW.attempt_count < OLD.attempt_count THEN
                RAISE EXCEPTION 'jobs_attempt_count_monotonic: attempt_count cannot decrease'
                    USING ERRCODE = 'check_violation';
            END IF;
            IF NEW.status IS DISTINCT FROM OLD.status
               AND (OLD.status::text, NEW.status::text) NOT IN (VALUES {TRANSITIONS_SQL}) THEN
                RAISE EXCEPTION 'jobs_valid_status_transition: % -> % is not allowed',
                    OLD.status, NEW.status
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_jobs_state_machine
            BEFORE UPDATE ON jobs
            FOR EACH ROW EXECUTE FUNCTION jobs_enforce_state_machine()
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER trg_jobs_state_machine ON jobs")
    op.execute("DROP FUNCTION jobs_enforce_state_machine()")
    op.drop_index("ix_outbox_events_aggregate", table_name="outbox_events")
    op.drop_index("ix_jobs_queued_updated_at", table_name="jobs")
    op.drop_index("ix_jobs_running_heartbeat", table_name="jobs")
    op.drop_index("ix_jobs_retry_due", table_name="jobs")
    op.drop_table("etl_batches")
    op.drop_table("job_results")
    for name in (
        "ck_failure_analyses_fallback_has_reason",
        "ck_failure_analyses_feedback_comment_length",
        "ck_failure_analyses_feedback_complete",
        "ck_failure_analyses_feedback_rating_valid",
        "ck_failure_analyses_recommended_action_code_valid",
    ):
        op.drop_constraint(op.f(name), "failure_analyses", type_="check")
    op.drop_constraint(op.f("uq_failure_analyses_request_id"), "failure_analyses", type_="unique")
    for column in (
        "feedback_at",
        "feedback_by",
        "feedback_comment",
        "feedback_rating",
        "job_recovered",
        "action_attempted",
        "request_id",
        "fallback_reason",
        "recommended_action_code",
    ):
        op.drop_column("failure_analyses", column)
    op.execute("DELETE FROM recovery_actions WHERE action_type = 'REDISPATCHED'")
    op.drop_constraint(
        op.f("ck_recovery_actions_action_type_valid"), "recovery_actions", type_="check"
    )
    op.create_check_constraint(
        op.f("ck_recovery_actions_action_type_valid"),
        "recovery_actions",
        f"action_type IN ({OLD_ACTIONS})",
    )
