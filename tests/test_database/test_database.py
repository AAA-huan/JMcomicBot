"""数据库管理器初始化与表结构创建测试"""

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
import pytest

from src.database.database import DatabaseManager
from src.database.migrations import backup_database


class TestDatabaseManager:
    """数据库管理器测试类"""

    def test_init_db_creates_tables(self, db_manager: DatabaseManager) -> None:
        """初始化后应创建全部预期的表"""
        tables = set(inspect(db_manager.engine).get_table_names())
        expected = {
            "manga",
            "manga_file",
            "task_log",
            "user_info",
            "group_info",
            "permission",
            "setting",
        }
        assert expected.issubset(tables)

    def test_management_schema_constraints_exist(
        self, db_manager: DatabaseManager
    ) -> None:
        """管理表应包含关键外键、唯一约束和复合索引"""
        inspector = inspect(db_manager.engine)

        assert "uq_tag_normalized_name" in {
            constraint["name"] for constraint in inspector.get_unique_constraints("tag")
        }
        assert {
            tuple(foreign_key["constrained_columns"])
            for foreign_key in inspector.get_foreign_keys("task_event")
        } == {("task_id",)}
        assert {index["name"] for index in inspector.get_indexes("operation_task")} >= {
            "ix_operation_task_status_created",
            "ix_operation_task_manga_created",
        }

    def test_database_backup_uses_consistent_sqlite_copy(self, tmp_path) -> None:
        """迁移前备份应可被 SQLite 正常打开并读取。"""
        db = DatabaseManager(db_path=str(tmp_path / "data"))
        db.init_db()
        backup_path = tmp_path / "backup" / "main.db.bak"
        backup_database(db.engine, str(backup_path))
        db.close()

        assert backup_path.exists()
        with backup_path.open("rb") as backup_file:
            assert backup_file.read(16) == b"SQLite format 3\x00"

    def test_session_can_write(self, db_manager: DatabaseManager) -> None:
        """会话应能执行插入操作"""
        from src.database.models import Setting

        session = db_manager.get_session()
        try:
            session.add(Setting(key="test", value="ok"))
            session.commit()
            assert session.get(Setting, "test").value == "ok"
        finally:
            session.close()

    def test_db_file_created(self, tmp_path) -> None:
        """数据库文件路径应指向 data 目录下的 main.db"""
        db = DatabaseManager(db_path=str(tmp_path / "data"))
        db.init_db()
        assert (tmp_path / "data" / "main.db").exists()
        db.close()

    def test_close_is_idempotent(self, db_manager: DatabaseManager) -> None:
        """close 调用两次不应抛出异常"""
        db_manager.close()
        db_manager.close()

    def test_sqlite_reliability_pragmas_are_enabled(
        self, db_manager: DatabaseManager
    ) -> None:
        """每个连接都应启用外键、WAL、忙等待和合理同步级别"""
        with db_manager.get_session() as session:
            values = {
                name: session.execute(text(f"PRAGMA {name}")).scalar()
                for name in (
                    "foreign_keys",
                    "journal_mode",
                    "busy_timeout",
                    "synchronous",
                )
            }

        assert values == {
            "foreign_keys": 1,
            "journal_mode": "wal",
            "busy_timeout": 5000,
            "synchronous": 1,
        }

    def test_schema_version_is_recorded(self, db_manager: DatabaseManager) -> None:
        """初始化数据库时应记录当前 schema 版本"""
        with db_manager.get_session() as session:
            alembic_version = session.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar()
            version = session.execute(
                text("SELECT MAX(version) FROM schema_version")
            ).scalar()

        assert alembic_version == "0033_manga_chapters"
        assert version == 33

    def test_task_summary_migration_backfills_existing_tasks(self, tmp_path) -> None:
        """0021 应为旧任务回填摘要，且保留原有任务状态。"""
        project_root = Path(__file__).resolve().parents[2]
        database_path = tmp_path / "task-summary.db"
        config = Config(str(project_root / "alembic.ini"))
        config.set_main_option("script_location", str(project_root / "alembic"))
        config.set_main_option("sqlalchemy.url", f"sqlite:///{database_path}")
        command.upgrade(config, "0020_allow_pending_download_task")

        engine = create_engine(f"sqlite:///{database_path}")
        try:
            with engine.begin() as connection:
                connection.execute(text("""
                        INSERT INTO operation_task (
                            id, task_type, source, status, stage, progress,
                            manga_id, requested_by, attempt_count, created_at, updated_at
                        ) VALUES (
                            'task-1', 'download', 'qq', 'queued', 'queued', NULL,
                            '350234', '10001', 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                        )
                    """))

            command.upgrade(config, "head")

            with engine.connect() as connection:
                row = connection.execute(
                    text(
                        "SELECT summary, status FROM operation_task WHERE id = 'task-1'"
                    )
                ).one()
            assert row == ("下载漫画 350234", "queued")
        finally:
            engine.dispose()

    def test_outdated_schema_version_is_synchronized(self, tmp_path) -> None:
        """Alembic 已升级到最新版本时应同步过旧的辅助版本号。"""
        db = DatabaseManager(db_path=str(tmp_path / "data"))
        try:
            db.init_db()
            with db.engine.begin() as connection:
                connection.execute(text("DELETE FROM schema_version"))
                connection.execute(
                    text(
                        "INSERT INTO schema_version(version, applied_at) "
                        "VALUES (17, CURRENT_TIMESTAMP)"
                    )
                )

            db.init_db()

            with db.get_session() as session:
                version = session.execute(
                    text("SELECT MAX(version) FROM schema_version")
                ).scalar_one()
            assert version == 33
        finally:
            db.close()

    def test_unknown_schema_version_is_rejected(self, tmp_path) -> None:
        """数据库版本高于代码支持范围时必须停止初始化"""
        db = DatabaseManager(db_path=str(tmp_path / "data"))
        db.init_db()
        db.close()

        with db.engine.begin() as connection:
            connection.execute(text("DELETE FROM schema_version"))
            connection.execute(
                text(
                    "INSERT INTO schema_version(version, applied_at) "
                    "VALUES (999, CURRENT_TIMESTAMP)"
                )
            )

        try:
            with pytest.raises(RuntimeError, match="高于当前代码支持的版本"):
                db.init_db()
        finally:
            db.close()

    def test_init_db_is_idempotent_with_alembic(self, tmp_path) -> None:
        """重复初始化同一个数据库不应重复应用迁移。"""
        db = DatabaseManager(db_path=str(tmp_path / "data"))
        try:
            db.init_db()
            backup_path = tmp_path / "data" / "main.db.pre-migration.bak"
            initial_backup_mtime = backup_path.stat().st_mtime_ns
            db.init_db()

            with db.get_session() as session:
                versions = (
                    session.execute(text("SELECT version_num FROM alembic_version"))
                    .scalars()
                    .all()
                )

            assert versions == ["0033_manga_chapters"]
            assert backup_path.stat().st_mtime_ns == initial_backup_mtime
        finally:
            db.close()

    def test_fresh_database_with_download_root_initializes(self, tmp_path) -> None:
        """全新数据库配置下载根目录时不应因缺少旧表而中断初始化。"""
        download_root = tmp_path / "downloads"
        download_root.mkdir()
        db = DatabaseManager(
            db_path=str(tmp_path / "data"), download_root=str(download_root)
        )
        try:
            db.init_db()

            with db.get_session() as session:
                file_count = session.execute(
                    text("SELECT COUNT(*) FROM manga_file")
                ).scalar()

            assert file_count == 0
        finally:
            db.close()

    def test_management_query_indexes_exist(self, db_manager: DatabaseManager) -> None:
        """管理列表的筛选和稳定排序应有对应索引。"""
        inspector = inspect(db_manager.engine)
        expected = {
            "operation_task": {
                "ix_operation_task_type_status_created",
                "ix_operation_task_source_created",
            },
            "audit_event": {"ix_audit_event_source_created"},
            "reading_progress": {"ix_reading_progress_updated"},
            "user_info": {"ix_user_info_last_seen"},
            "group_info": {"ix_group_info_last_seen"},
        }
        for table_name, index_names in expected.items():
            actual = {index["name"] for index in inspector.get_indexes(table_name)}
            assert index_names <= actual

    def test_task_and_audit_constraints_exist(
        self, db_manager: DatabaseManager
    ) -> None:
        """任务和审计表应具备状态约束、审计索引及必填摘要。"""
        inspector = inspect(db_manager.engine)
        task_checks = {
            item["name"] for item in inspector.get_check_constraints("operation_task")
        }
        event_checks = {
            item["name"] for item in inspector.get_check_constraints("task_event")
        }
        audit_checks = {
            item["name"] for item in inspector.get_check_constraints("audit_event")
        }
        audit_indexes = {item["name"] for item in inspector.get_indexes("audit_event")}
        task_columns = {
            item["name"]: item for item in inspector.get_columns("operation_task")
        }

        assert {
            "ck_operation_task_type",
            "ck_operation_task_source",
            "ck_operation_task_status",
            "ck_operation_task_progress",
            "ck_operation_task_attempt_count",
        } <= task_checks
        assert "ck_task_event_progress" in event_checks
        assert "ck_audit_event_source" in audit_checks
        assert "ix_audit_event_actor_created" in audit_indexes
        assert inspect(db_manager.engine).get_foreign_keys("operation_task") == []
        assert task_columns["summary"]["nullable"] is False

    def test_stage_one_relations_and_uniqueness(
        self, db_manager: DatabaseManager
    ) -> None:
        """漫画内章节序号唯一及标签双向级联关系应由数据库保证。"""
        inspector = inspect(db_manager.engine)
        file_indexes = {
            index["name"]: index for index in inspector.get_indexes("manga_file")
        }
        relation_foreign_keys = {
            tuple(item["constrained_columns"]): item
            for item in inspector.get_foreign_keys("manga_tag")
        }
        relation_primary_key = inspector.get_pk_constraint("manga_tag")

        assert file_indexes["uq_manga_file_manga_chapter"]["unique"] == 1
        assert file_indexes["uq_manga_file_manga_chapter"]["column_names"] == [
            "manga_id",
            "chapter_index",
        ]
        assert file_indexes["uq_manga_file_relative_path"]["unique"] == 1
        assert relation_foreign_keys[("manga_id",)]["referred_table"] == "manga"
        assert relation_foreign_keys[("manga_id",)]["options"]["ondelete"] == "CASCADE"
        assert relation_foreign_keys[("tag_id",)]["referred_table"] == "tag"
        assert relation_foreign_keys[("tag_id",)]["options"]["ondelete"] == "CASCADE"
        assert relation_primary_key["constrained_columns"] == ["manga_id", "tag_id"]

    def test_key_queries_use_expected_indexes(
        self, db_manager: DatabaseManager
    ) -> None:
        """漫画列表和标签筛选查询应命中阶段 0 规定的索引。"""
        with db_manager.get_session() as session:
            manga_plan = session.execute(
                text(
                    "EXPLAIN QUERY PLAN SELECT id FROM manga "
                    "WHERE status = 'downloaded' "
                    "ORDER BY downloaded_at DESC, id LIMIT 50"
                )
            ).all()
            tag_plan = session.execute(
                text(
                    "EXPLAIN QUERY PLAN SELECT manga_tag.manga_id "
                    "FROM manga_tag JOIN tag ON manga_tag.tag_id = tag.id "
                    "WHERE tag.normalized_name = 'test'"
                )
            ).all()

        manga_details = " ".join(str(row[-1]) for row in manga_plan)
        tag_details = " ".join(str(row[-1]) for row in tag_plan)
        assert "ix_manga_status_downloaded" in manga_details
        assert "normalized_name=?" in tag_details
        assert "ix_manga_tag_tag_id_manga_id" in tag_details

    def test_task_and_audit_queries_use_expected_indexes(
        self, db_manager: DatabaseManager
    ) -> None:
        """任务列表与审计查询应命中阶段 2 规定的索引。"""
        with db_manager.get_session() as session:
            task_plan = session.execute(
                text(
                    "EXPLAIN QUERY PLAN SELECT id FROM operation_task "
                    "WHERE status = 'succeeded' "
                    "ORDER BY created_at DESC, id LIMIT 20"
                )
            ).all()
            audit_plan = session.execute(
                text(
                    "EXPLAIN QUERY PLAN SELECT id FROM audit_event "
                    "WHERE event_type = 'download.completed' "
                    "ORDER BY created_at DESC, id LIMIT 20"
                )
            ).all()

        task_details = " ".join(str(row[-1]) for row in task_plan)
        audit_details = " ".join(str(row[-1]) for row in audit_plan)
        assert "ix_operation_task_status_created" in task_details
        assert "ix_audit_event_type_created" in audit_details
