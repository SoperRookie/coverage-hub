"""测试洞察的异步任务、测试点和评审历史。"""
from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "insight_jobs",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("service_id", sa.Integer, sa.ForeignKey("services.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("head", sa.String(100), nullable=False),
        sa.Column("base", sa.String(100)),
        sa.Column("scan_id", sa.String(32)),
        sa.Column("engine", sa.String(80)),
        sa.Column("runner_id", sa.String(80)),
        sa.Column("lease", sa.String(64)),
        sa.Column("expires_at", sa.DateTime),
        sa.Column("error", sa.Text),
        sa.Column("params", sa.JSON, nullable=False),
    )
    op.create_index("ix_insight_jobs_service_time", "insight_jobs", ["service_id", "created_at"])
    op.create_index("ix_insight_jobs_runner_status", "insight_jobs", ["runner_id", "status"])
    op.create_table(
        "insight_points",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("job_id", sa.String(32), sa.ForeignKey("insight_jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("scan_id", sa.String(32), nullable=False),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("detail", sa.JSON, nullable=False),
        sa.Column("history", sa.JSON, nullable=False),
    )
    op.create_index("ix_insight_points_scan", "insight_points", ["scan_id"])
    op.create_index("ix_insight_points_job", "insight_points", ["job_id"])


def downgrade():
    op.drop_table("insight_points")
    op.drop_table("insight_jobs")
