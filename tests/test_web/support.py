"""Web API 测试共享依赖构造工具。"""

from pathlib import Path
from threading import Lock
from typing import Dict, List, Optional, Tuple

import time

from argon2 import PasswordHasher
from starlette.testclient import TestClient

from src.config.manager import ConfigManager
from src.database.database import DatabaseManager
from src.download.progress import DownloadProgressTracker
from src.database.models import utc_now
from src.database.repositories import (
    AuditEventRepository,
    FavoriteRepository,
    FolderRepository,
    JmFavoriteRepository,
    MangaBlacklistRepository,
    MangaRepository,
    MangaTagRepository,
    OperationTaskRepository,
    PermissionRepository,
    ReadingProgressRepository,
    ReadingSettingRepository,
    ScanRecordRepository,
    SettingHistoryRepository,
    SettingRepository,
    TaskEventRepository,
    UserGroupRepository,
    WebAdminRepository,
    WebSessionRepository,
)
from src.permission.manager import PermissionManager
from src.service import (
    ChapterizeService,
    DataMigrationService,
    DownloadQueueService,
    MangaBlacklistService,
    MangaService,
    MangaUpdateService,
    OperationTaskService,
    OptionFileService,
    PageImageService,
    PermissionService,
    ReadingProgressService,
    ReadingSettingService,
    RepairService,
    ScanService,
    SettingsService,
    VerifyService,
)
from src.service.admin_qq_service import AdminQQService
from src.service.favorite_service import FavoriteService
from src.service.folder_service import FolderService
from src.service.jm_collect_service import JmCollectService
from src.service.jm_favorite_service import JmFavoriteService
from src.service.jm_search_service import JmSearchService
from src.service.query_service import (
    AuditQueryService,
    MangaQueryService,
    TaskQueryService,
)
from src.service.recovery_prompt import RecoveryPrompt
from src.service.results import DownloadRequestItem
from src.service.settings_service import EFFECT_IMMEDIATE, SETTING_DEFINITIONS
from src.service.system_service import SystemService
from src.service.web_auth_service import WebAuthService
from src.web.app import create_web_app
from src.web.dependencies import WebDependencies
from src.web.events.bus import WebEventBus

PASSWORD = "correct-horse-battery-staple"


class _ConfigManagerStub(ConfigManager):
    """仅提供 config_dict 的配置管理器替身。"""

    def __init__(
        self, config_dict: Optional[Dict[str, object]] = None, env_file=None
    ) -> None:
        super().__init__(env_file=env_file)
        self.config_dict: Dict[str, object] = dict(config_dict or {})


class FakeDownloadQueue:
    """测试用下载队列网关：记录入队与取消，不执行真实下载。"""

    def __init__(self, task_service: OperationTaskService) -> None:
        self.task_service = task_service
        self.queued_task_ids: Dict[str, str] = {}
        self.requested_manga_ids: List[str] = []
        self.paused = False
        self._lock = Lock()

    def pause(self) -> bool:
        if self.paused:
            return False
        self.paused = True
        return True

    def resume(self) -> bool:
        if not self.paused:
            return False
        self.paused = False
        return True

    def is_paused(self) -> bool:
        return self.paused

    def get_queue_status(self) -> Dict[str, object]:
        """返回与真实下载管理器一致的最小队列状态。"""
        return {
            "running": True,
            "paused": self.paused,
            "queue_size": len(self.queued_task_ids),
            "pending_count": len(self.queued_task_ids),
            "current_manga_id": None,
        }

    def request_download(self, manga_id: str, context, notifier) -> DownloadRequestItem:
        del notifier
        with self._lock:
            existing_task_id = self.queued_task_ids.get(manga_id)
            if existing_task_id is not None:
                return DownloadRequestItem(
                    manga_id=manga_id,
                    status="duplicate",
                    task_id=existing_task_id,
                )
            task = self.task_service.create("download", context, manga_id=manga_id)
            self.queued_task_ids[manga_id] = task.id
            self.requested_manga_ids.append(manga_id)
            return DownloadRequestItem(
                manga_id=manga_id, status="queued", task_id=task.id
            )

    def request_sync_update(
        self, manga_id: str, context, missing_count: int, notifier=None
    ) -> DownloadRequestItem:
        """同步更新入队替身：任务 detail.mode 记为 sync_missing。"""
        del notifier
        with self._lock:
            existing_task_id = self.queued_task_ids.get(manga_id)
            if existing_task_id is not None:
                return DownloadRequestItem(
                    manga_id=manga_id,
                    status="duplicate",
                    task_id=existing_task_id,
                )
            task = self.task_service.create(
                "download",
                context,
                manga_id=manga_id,
                summary=f"同步更新缺失章节（{missing_count} 章）",
                detail={"mode": "sync_missing"},
            )
            self.queued_task_ids[manga_id] = task.id
            return DownloadRequestItem(
                manga_id=manga_id, status="queued", task_id=task.id
            )

    def find_active_download(self, manga_id: str) -> Optional[str]:
        with self._lock:
            return self.queued_task_ids.get(manga_id)

    def enqueue_existing_task(self, manga_id, task_id, context=None) -> bool:
        # 测试替身：记录入队，不真正下载；重复 manga_id 返回 False
        del context
        with self._lock:
            if manga_id in self.queued_task_ids:
                return False
            self.queued_task_ids[manga_id] = task_id
            return True

    def cancel_download(self, manga_id: str) -> bool:
        with self._lock:
            task_id = self.queued_task_ids.pop(manga_id, None)
        if task_id is None:
            return False
        self.task_service.cancel(task_id)
        return True

    def cancel_all_downloads(self) -> int:
        with self._lock:
            task_ids = list(self.queued_task_ids.values())
            self.queued_task_ids.clear()
        for task_id in task_ids:
            self.task_service.cancel(task_id)
        return len(task_ids)


class FakeMessageManager:
    """发送队列测试替身：与 MessageManager 相同的暂停语义，状态经 SettingsService 持久化。"""

    def __init__(self, settings_service: SettingsService) -> None:
        self.settings_service = settings_service
        self._paused = settings_service.is_send_queue_paused()

    def get_send_queue_status(self) -> Dict[str, object]:
        """返回与真实发送队列一致的最小状态。"""
        return {
            "running": True,
            "paused": self._paused,
            "queue_size": 0,
            "pending_count": 0,
            "current_file": None,
        }

    def is_paused(self) -> bool:
        return self._paused

    def pause(self) -> bool:
        """幂等暂停；持久化后重启保持，与 MessageManager.pause 一致。"""
        if self._paused:
            return False
        self.settings_service.set_send_queue_paused(True)
        self._paused = True
        return True

    def resume(self) -> bool:
        """幂等恢复。"""
        if not self._paused:
            return False
        self.settings_service.set_send_queue_paused(False)
        self._paused = False
        return True


class WebTestContext:
    """测试依赖集合与可观测的替身句柄。"""

    def __init__(
        self,
        dependencies: WebDependencies,
        download_queue: FakeDownloadQueue,
        message_manager: FakeMessageManager,
        event_bus: WebEventBus,
        shutdown_calls: List[object],
        reconnect_calls: List[bool],
        restart_calls: List[object],
        applied_settings: Dict[str, object],
        recovery_prompt_holder: Dict[str, Optional[RecoveryPrompt]],
    ) -> None:
        self.dependencies = dependencies
        self.download_queue = download_queue
        self.message_manager = message_manager
        self.event_bus = event_bus
        self.shutdown_calls = shutdown_calls
        self.reconnect_calls = reconnect_calls
        self.restart_calls = restart_calls
        self.applied_settings = applied_settings
        # 恢复询问由测试按需注入，未注入时端点返回 pending=false
        self.recovery_prompt_holder = recovery_prompt_holder


def build_web_context(  # pylint: disable=too-many-locals
    db_manager: DatabaseManager,
    download_root: Path,
    config_dict: Optional[Dict[str, object]] = None,
) -> WebTestContext:
    """构造完整 WebDependencies，并保留替身调用记录供断言。"""
    shutdown_calls: List[object] = []
    reconnect_calls: List[bool] = []
    restart_calls: List[object] = []
    applied_settings: Dict[str, object] = {}
    recovery_prompt_holder: Dict[str, Optional[RecoveryPrompt]] = {}

    manga_repo = MangaRepository(db_manager, download_root=str(download_root))
    tag_repo = MangaTagRepository(db_manager)
    favorite_repo = FavoriteRepository(db_manager)
    folder_repo = FolderRepository(db_manager)
    operation_task_repo = OperationTaskRepository(db_manager)
    audit_repo = AuditEventRepository(db_manager)
    event_bus = WebEventBus()
    download_progress_tracker = DownloadProgressTracker(event_bus.publish)
    task_service = OperationTaskService(
        operation_task_repo,
        TaskEventRepository(db_manager),
        audit_repo,
        event_publisher=event_bus,
    )
    permission_manager = PermissionManager(PermissionRepository(db_manager))
    download_queue = FakeDownloadQueue(task_service)
    blacklist_repo = MangaBlacklistRepository(db_manager)
    delete_binding = bool((config_dict or {}).get("BLACKLIST_DELETE_BINDING", False))
    manga_service_holder: Dict[str, MangaService] = {}
    blacklist_service = MangaBlacklistService(
        blacklist_repository=blacklist_repo,
        manga_repository=manga_repo,
        audit_repository=audit_repo,
        task_service=task_service,
        manga_service_provider=lambda: manga_service_holder["service"],
        delete_binding=delete_binding,
    )

    settings_service = SettingsService(
        SettingRepository(db_manager),
        SettingHistoryRepository(db_manager),
        audit_repo,
        _ConfigManagerStub(config_dict, str(Path(db_manager.db_dir) / ".env")),  # type: ignore[arg-type]
    )

    def make_applier(key: str):
        def apply(value: object) -> None:
            applied_settings[key] = value

        return apply

    settings_service.register_appliers(
        {
            definition.key: make_applier(definition.key)
            for definition in SETTING_DEFINITIONS
            if definition.editable and definition.effect == EFFECT_IMMEDIATE
        }
    )

    # 发送队列替身：与真实 MessageManager 相同的暂停语义，不启动后台线程
    message_manager = FakeMessageManager(settings_service)

    def request_reconnect() -> bool:
        reconnect_calls.append(True)
        return True

    def request_shutdown(operation_context) -> None:
        shutdown_calls.append(operation_context)

    def request_restart(operation_context) -> None:
        restart_calls.append(operation_context)

    manga_service = MangaService(
        manga_repository=manga_repo,
        tag_repository=tag_repo,
        audit_repository=audit_repo,
        operation_task_service=task_service,
        download_root=str(download_root),
        download_conflict_checker=download_queue.find_active_download,
        send_conflict_checker=lambda _manga_id: False,
        blacklist_service=blacklist_service,
        blacklist_delete_binding=delete_binding,
    )
    manga_service_holder["service"] = manga_service

    dependencies = WebDependencies(
        chapterize_service=ChapterizeService(
            manga_repository=manga_repo,
            audit_repository=audit_repo,
            operation_task_service=task_service,
            download_root=str(download_root),
        ),
        auth_service=WebAuthService(
            WebAdminRepository(db_manager),
            WebSessionRepository(db_manager),
            audit_repo,
            session_hours=24,
            password_hasher=PasswordHasher(
                time_cost=1,
                memory_cost=8192,
                parallelism=1,
            ),
        ),
        manga_query_service=MangaQueryService(
            manga_repo,
            tag_repo,
            blacklist_repository=blacklist_repo,
            folder_repository=folder_repo,
        ),
        task_query_service=TaskQueryService(operation_task_repo),
        system_service=SystemService(
            version="test-version",
            started_at=utc_now(),
            manga_repository=manga_repo,
            connection_provider=lambda: True,
            download_queue_provider=download_queue.get_queue_status,
            send_queue_provider=message_manager.get_send_queue_status,
            reconnect_requester=request_reconnect,
            shutdown_requester=request_shutdown,
            restart_requester=request_restart,
            audit_repository=audit_repo,
        ),
        manga_service=manga_service,
        manga_update_service=MangaUpdateService(
            manga_repository=manga_repo,
            audit_repository=audit_repo,
            operation_task_service=task_service,
            download_queue=download_queue,
        ),
        manga_blacklist_service=blacklist_service,
        download_service=DownloadQueueService(
            download_queue,
            task_service,
            blacklist_service=blacklist_service,
            downloaded_checker=manga_repo,
        ),
        message_manager=message_manager,
        permission_service=PermissionService(
            permission_manager,
            audit_repo,
            UserGroupRepository(db_manager),
        ),
        settings_service=settings_service,
        option_file_service=OptionFileService(
            option_file_path=str(download_root / "option.yml"),
            audit_repository=audit_repo,
        ),
        data_migration_service=DataMigrationService(
            db_manager,
            audit_repo,
            db_path_config=str(db_manager.db_dir),
            manga_download_path=str(download_root),
        ),
        repair_service=RepairService(
            manga_repo,
            tag_repo,
            ScanRecordRepository(db_manager),
            task_service,
            download_root=str(download_root),
        ),
        scan_service=ScanService(
            manga_repo,
            tag_repo,
            ScanRecordRepository(db_manager),
            task_service,
            download_root=str(download_root),
        ),
        reading_progress_service=ReadingProgressService(
            ReadingProgressRepository(db_manager), manga_repo, audit_repo
        ),
        reading_setting_service=ReadingSettingService(
            ReadingSettingRepository(db_manager), audit_repo
        ),
        page_image_service=PageImageService(),
        favorite_service=FavoriteService(favorite_repo, audit_repo),
        folder_service=FolderService(folder_repo, audit_repo),
        jm_favorite_service=JmFavoriteService(JmFavoriteRepository(db_manager)),
        jm_search_service=JmSearchService(),
        jm_collect_service=JmCollectService(manga_repo, tag_repo, favorite_repo),
        recovery_prompt_provider=lambda: recovery_prompt_holder.get("prompt"),
        admin_qq_service=AdminQQService(
            WebAdminRepository(db_manager), permission_manager, audit_repo
        ),
        event_bus=event_bus,
        download_progress_tracker=download_progress_tracker,
        audit_query_service=AuditQueryService(audit_repo),
        verify_service=VerifyService(
            manga_repo,
            ScanRecordRepository(db_manager),
            task_service,
            download_root=str(download_root),
        ),
    )
    return WebTestContext(
        dependencies=dependencies,
        download_queue=download_queue,
        message_manager=message_manager,
        event_bus=event_bus,
        shutdown_calls=shutdown_calls,
        reconnect_calls=reconnect_calls,
        restart_calls=restart_calls,
        applied_settings=applied_settings,
        recovery_prompt_holder=recovery_prompt_holder,
    )


def create_client_for(
    db_manager: DatabaseManager, host: str = "127.0.0.1"
) -> Tuple[TestClient, WebTestContext]:
    """基于临时目录构造测试客户端与可观测上下文。"""
    root = Path(db_manager.db_dir).parent
    context = build_web_context(db_manager, root)
    return create_test_client(context.dependencies, host), context


def wait_for_queued_downloads(
    download_queue: FakeDownloadQueue,
    manga_ids: List[str],
    timeout: float = 3.0,
) -> None:
    """等待后台批量入队把指定漫画写入内存队列替身。"""
    expected = set(manga_ids)
    deadline = time.monotonic() + timeout
    while True:
        missing = expected - download_queue.queued_task_ids.keys()
        if not missing:
            return
        if time.monotonic() >= deadline:
            raise AssertionError(f"等待内存队列入队超时，缺少漫画: {sorted(missing)}")
        time.sleep(0.01)


def wait_for_active_downloads(
    db_manager: DatabaseManager,
    manga_ids: List[str],
    timeout: float = 3.0,
) -> Dict[str, object]:
    """等待后台批量入队创建指定漫画的活动下载任务。"""
    expected = set(manga_ids)
    repository = OperationTaskRepository(db_manager)
    deadline = time.monotonic() + timeout
    while True:
        active = {
            task.manga_id: task
            for task in repository.list_active_downloads()
            if task.manga_id in expected
        }
        if expected <= active.keys():
            return active
        if time.monotonic() >= deadline:
            raise AssertionError(
                f"等待下载任务入队超时，缺少漫画: {sorted(expected - active.keys())}"
            )
        time.sleep(0.01)


def create_test_client(
    dependencies: WebDependencies,
    host: str = "127.0.0.1",
    status_interval_seconds: float = 2.0,
    web_host: str = "127.0.0.1",
    web_port: int = 7999,
    host_header: str = "127.0.0.1",
) -> TestClient:
    """构造带固定 Host 头的测试客户端。

    web_host 用于模拟 WEBUI_HOST 配置（0.0.0.0 表示局域网模式）；
    host_header 决定请求携带的 Host 头。
    """
    return TestClient(
        create_web_app(
            dependencies,
            web_host=web_host,
            web_port=web_port,
            status_interval_seconds=status_interval_seconds,
        ),
        client=(host, 50000),
        headers={"Host": host_header},
    )


def setup_and_login(client: TestClient) -> None:
    """完成首次设置与登录，并校验会话 Cookie 安全属性。"""
    setup_response = client.post("/api/v1/auth/setup", json={"password": PASSWORD})
    assert setup_response.status_code == 201
    login_response = client.post("/api/v1/auth/login", json={"password": PASSWORD})
    assert login_response.status_code == 200
    cookie = login_response.headers["set-cookie"]
    assert "HttpOnly" in cookie
    assert "SameSite=strict" in cookie


def csrf_headers(client: TestClient) -> dict[str, str]:
    """返回使用真实 CSRF Cookie 的请求头。"""
    return {"X-CSRF-Token": client.cookies["jmbot_csrf"]}


def test_root(db_manager) -> Path:
    """与 create_client_for 相同的临时根目录（db 目录的父目录）。"""
    return Path(db_manager.db_dir).parent
