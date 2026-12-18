"""仅替换调帧触发器，保留历史标注和发布序号。"""
from alembic import op

from app.authority_triggers import FIXED_INTERVAL, TRIGGERS

revision = "0024"
down_revision = "0023"
branch_labels = depends_on = None


def _refresh(connection, definitions):
    for name in FIXED_INTERVAL:
        connection.exec_driver_sql(f"DROP TRIGGER IF EXISTS {name}")
        connection.exec_driver_sql(f"CREATE TRIGGER {name} {definitions[name]}")


def upgrade():
    connection = op.get_bind()
    if connection.dialect.name == "sqlite":
        _refresh(connection, TRIGGERS)


def downgrade():
    connection = op.get_bind()
    if connection.dialect.name != "sqlite":
        return
    for source, owner in (
        ("annotations a", "a"),
        ("submission_annotations a JOIN submissions s ON s.id=a.submission_id", "s"),
    ):
        if connection.exec_driver_sql(f"""
            SELECT 1 FROM {source} JOIN videos v ON v.id={owner}.video_id
            WHERE v.source='heuristic' AND (
                a.start_frame IS NOT json_extract(v.heuristic_input,'$.event_frame_range.start')
                OR a.end_frame IS NOT json_extract(v.heuristic_input,'$.event_frame_range.end'))
            LIMIT 1""").first():
            raise RuntimeError("Adjusted algorithm intervals require 0024")
    _refresh(connection, FIXED_INTERVAL)
