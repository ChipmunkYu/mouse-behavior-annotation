"""导出历史、正式基线和独立发布序号。"""
from alembic import op
import sqlalchemy as sa

from app.models import ClipPublication, ExportBaseline

revision = "0023"
down_revision = "0022"


def upgrade():
    ClipPublication.__table__.create(op.get_bind())
    # 旧片段全部先于首个可信快照；不为旧导出推测边界或请求范围。
    op.execute("""INSERT INTO clip_publications(clip_id)
                  SELECT id FROM clips WHERE submission_annotation_id IS NOT NULL ORDER BY id""")
    op.add_column("background_jobs", sa.Column("export_source", sa.String(16)))
    op.add_column("background_jobs", sa.Column("export_summary", sa.JSON()))
    ExportBaseline.__table__.create(op.get_bind())
    op.execute("""UPDATE background_jobs SET export_source =
                  coalesce(json_extract(payload, '$.source'), 'manual') WHERE job_type='export'""")
    op.create_index("ix_export_history", "background_jobs", ["project_id", "job_type", "export_source", "id"])


def downgrade():
    raise RuntimeError("Cannot discard permanent export baselines and publication order")
