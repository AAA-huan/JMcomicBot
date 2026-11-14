"""漫画章节化改造：一章一个 PDF 文件记录。

- `manga_file` 新增 `chapter_index`（0=整本旧合并文件，章节从 1 开始）、
  `photo_id`（JM 章节照片 ID）、`chapter_title`（远程章节标题）；
  唯一约束由「一漫画一条文件记录」放宽为「一漫画内章节序号唯一」；
- `operation_task` 新增 `detail` JSON（保存任务执行参数，如下载模式与
  批量检查报告），任务类型枚举增加 `split`（旧库拆分）与 `check_update`
  （批量检查更新）；
- `reading_setting` 新增 `auto_next_chapter`（读完当前章自动进入下一章开关）。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0033_manga_chapters"
down_revision: Union[str, None] = "0032_manga_folders"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TASK_TYPES = (
    "('download', 'scan', 'repair', 'delete', 'backup', 'verify', 'blacklist', "
    "'send', 'split', 'check_update')"
)
_LEGACY_TASK_TYPES = (
    "('download', 'scan', 'repair', 'delete', 'backup', 'verify', 'blacklist', 'send')"
)


def upgrade() -> None:
    """新增章节字段与任务详情字段，放宽文件记录唯一约束。"""
    with op.batch_alter_table("manga_file") as batch_op:
        batch_op.add_column(
            sa.Column(
                "chapter_index",
                sa.Integer(),
                nullable=False,
                server_default="0",
                comment="章节序号，0=整本（旧合并文件），章节从 1 开始",
            )
        )
        batch_op.add_column(
            sa.Column(
                "photo_id",
                sa.String(32),
                nullable=True,
                comment="JM 章节照片 ID，整本记录为空",
            )
        )
        batch_op.add_column(
            sa.Column(
                "chapter_title",
                sa.String(255),
                nullable=True,
                comment="远程章节标题，整本记录为空",
            )
        )
        # 原唯一约束在 0008 中以唯一索引形式创建，batch 重建时按索引处理
        batch_op.drop_index("uq_manga_file_manga_id")
        batch_op.create_index(
            "uq_manga_file_manga_chapter",
            ["manga_id", "chapter_index"],
            unique=True,
        )

    with op.batch_alter_table("operation_task") as batch_op:
        batch_op.add_column(
            sa.Column(
                "detail",
                sa.JSON(),
                nullable=True,
                comment="任务执行参数，如下载模式与批量检查结果",
            )
        )
        batch_op.drop_constraint("ck_operation_task_type", type_="check")
        batch_op.create_check_constraint(
            "ck_operation_task_type",
            f"task_type IN {_TASK_TYPES}",
        )

    with op.batch_alter_table("reading_setting") as batch_op:
        batch_op.add_column(
            sa.Column(
                "auto_next_chapter",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("1"),
                comment="读完当前章自动进入下一章",
            )
        )


def downgrade() -> None:
    """存在章节文件记录或 split/check_update 任务时拒绝降级。"""
    connection = op.get_bind()
    chapter_count = connection.execute(
        sa.text("SELECT COUNT(*) FROM manga_file WHERE chapter_index != 0")
    ).scalar_one()
    if chapter_count:
        raise RuntimeError(
            f"存在 {chapter_count} 条章节文件记录，请先合并回整本后再降级"
        )
    special_task_count = connection.execute(
        sa.text(
            "SELECT COUNT(*) FROM operation_task "
            "WHERE task_type IN ('split', 'check_update')"
        )
    ).scalar_one()
    if special_task_count:
        raise RuntimeError(
            f"存在 {special_task_count} 条拆分/批量检查任务记录，请先清理后再降级"
        )

    with op.batch_alter_table("reading_setting") as batch_op:
        batch_op.drop_column("auto_next_chapter")

    with op.batch_alter_table("operation_task") as batch_op:
        batch_op.drop_constraint("ck_operation_task_type", type_="check")
        batch_op.create_check_constraint(
            "ck_operation_task_type",
            f"task_type IN {_LEGACY_TASK_TYPES}",
        )
        batch_op.drop_column("detail")

    with op.batch_alter_table("manga_file") as batch_op:
        batch_op.drop_index("uq_manga_file_manga_chapter")
        batch_op.create_index("uq_manga_file_manga_id", ["manga_id"], unique=True)
        batch_op.drop_column("chapter_index")
        batch_op.drop_column("photo_id")
        batch_op.drop_column("chapter_title")
