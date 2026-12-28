"""FastAPI 主应用

提供 RESTful API 接口。
"""
import os
from interfaces.api.settings import (
    BackendSettings,
    configure_process_environment,
    get_backend_settings,
)

# 必须在任何 HuggingFace/Transformers 导入前设置离线模式
configure_process_environment()

from pathlib import Path
import sys
import time
import logging
from contextlib import asynccontextmanager
from datetime import datetime

# 必须在其他应用模块导入前执行：将仓库根目录 `.env` 写入 os.environ
_PLOTPILOT_ROOT = Path(__file__).resolve().parents[1]
if str(_PLOTPILOT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLOTPILOT_ROOT))
try:
    from load_env import load_env

    load_env()
except Exception:
    # 无 .env 或非标准启动方式时忽略
    pass

# 配置日志（必须在导入其他模块前）
from interfaces.api.middleware.logging_config import (
    log_startup_banner,
    parse_log_level,
    setup_logging,
)

settings = get_backend_settings()
log_level = parse_log_level(settings.log_level)
log_file = settings.log_file
setup_logging(level=log_level, log_file=log_file)

logger = logging.getLogger(__name__)

from fastapi import Request, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
import threading
import signal

from interfaces.api.routes import register_api_routes
from interfaces.daemon_manager import AutopilotDaemonManager
from interfaces.runtime import BackendLifecycle, get_backend_lifecycle_settings
from interfaces.runtime_state import (
    _get_shared_state,
    get_shared_novel_state as get_shared_novel_state,
    shutdown_shared_state,
    update_shared_novel_state as update_shared_novel_state,
)

APP_RELEASE_VERSION = settings.release_version
BACKEND_BUILD_ID = settings.build_id
STARTUP_TIME = time.time()

log_startup_banner(
    logger,
    title="PlotPilot service is starting",
    fields={
        "Release": APP_RELEASE_VERSION,
        "Build": BACKEND_BUILD_ID,
        # 仅用于启动日志展示，保留本地时间可读性（不写入存储 / 不进入 API）
        "Time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "Log level": logging.getLevelName(log_level),
        "Log file": log_file,
        "Python": sys.version.split()[0],
        "Workdir": Path.cwd(),
    },
)

_FRONTEND_DIR = settings.frontend_dir
_FRONTEND_ASSETS_DIR = _FRONTEND_DIR / "assets"
_INDEX_HTML = _FRONTEND_DIR / "index.html"
_FAVICON = _FRONTEND_DIR / "favicon.svg"
_lifecycle: BackendLifecycle | None = None
_daemon_manager: AutopilotDaemonManager | None = None


def _get_lifecycle() -> BackendLifecycle:
    global _lifecycle
    if _lifecycle is None:
        _lifecycle = BackendLifecycle(
            logger=logger,
            startup_time=STARTUP_TIME,
            start_daemon=_start_autopilot_daemon_thread,
            stop_daemon=_stop_autopilot_daemon_thread,
            stop_async_bridge=_stop_async_bridge,
            stop_background_tasks=_stop_background_task_service,
            stop_persistence_consumer=_stop_persistence_consumer,
            stop_managed_resources=_stop_managed_resources,
            start_force_exit_watchdog=_start_force_exit_watchdog,
        )
    return _lifecycle


def _stop_background_task_service() -> None:
    from interfaces.api.dependencies import shutdown_background_task_service_if_initialized

    shutdown_background_task_service_if_initialized()


def _stop_async_bridge() -> None:
    from application.core.async_bridge import shutdown_async_bridge_executor_if_initialized

    shutdown_async_bridge_executor_if_initialized()


def _stop_persistence_consumer() -> None:
    from application.engine.services.persistence_queue import shutdown_persistence_queue_if_initialized

    shutdown_persistence_queue_if_initialized()


def _stop_managed_resources() -> None:
    from application.engine.services.resource_manager import shutdown_resource_manager_if_initialized

    try:
        shutdown_resource_manager_if_initialized()
    finally:
        shutdown_shared_state()


def _get_daemon_manager() -> AutopilotDaemonManager:
    global _daemon_manager
    if _daemon_manager is None:
        _daemon_manager = AutopilotDaemonManager(
            logger=logger,
            log_level=log_level,
            log_file=log_file,
            shared_state_provider=_get_shared_state,
        )
    return _daemon_manager


def _sync_daemon_compat_state() -> None:
    global _daemon_process, _daemon_stop_event
    manager = _get_daemon_manager()
    _daemon_process = manager.process
    _daemon_stop_event = manager.stop_event


# 后端 API / 静态资源保留前缀：不参与 SPA 兜底，未命中直接 404 JSON
_SPA_RESERVED_PREFIXES = ("api", "stats", "assets", "_", "favicon")


def _is_reserved_spa_path(full_path: str) -> bool:
    for prefix in _SPA_RESERVED_PREFIXES:
        if prefix in ("_", "favicon"):
            if full_path.startswith(prefix):
                return True
        elif full_path == prefix or full_path.startswith(prefix + "/"):
            return True
    return False

_FRONTEND_DIRECTORIES = ("assets", "fonts", "images")
_FRONTEND_FILES = ("boot-theme.js", "favicon.svg", "favicon.png", "icons.svg", "architecture.html")


def _register_frontend_resources(created: FastAPI, directory: Path) -> None:
    """Serve the public build resources without exposing arbitrary files in dist."""
    for name in _FRONTEND_DIRECTORIES:
        folder = directory / name
        if folder.is_dir():
            created.mount(f"/{name}", StaticFiles(directory=folder), name=f"frontend-{name}")

    def serve(path: Path):
        async def resource():
            return FileResponse(path)

        return resource

    for name in _FRONTEND_FILES:
        file = directory / name
        if file.is_file():
            created.add_api_route(
                f"/{name}", serve(file), methods=["GET", "HEAD"], include_in_schema=False,
                name=f"frontend-{name}",
            )


def _register_spa_fallback(created: FastAPI) -> None:
    from starlette.routing import Match

    # 快照：只包含兜底路由之前注册的真实路由，用于判断「路径存在但方法不对」→ 405
    existing_routes = list(created.router.routes)

    def _known_path_methods(path: str) -> set[str]:
        allowed: set[str] = set()
        probe = {"type": "http", "path": path, "root_path": "", "method": "__probe__"}
        for route in existing_routes:
            methods = getattr(route, "methods", None)
            if not methods:
                continue
            try:
                match, _ = route.matches(probe)
            except Exception:
                continue
            if match is not Match.NONE:
                allowed.update(methods)
        return allowed

    def _method_not_allowed(allowed: set[str]) -> JSONResponse:
        allow_header = ", ".join(sorted(allowed)) if allowed else "GET, HEAD"
        return JSONResponse(
            {"error": "Method Not Allowed"},
            status_code=405,
            headers={"Allow": allow_header},
        )

    def _slash_redirect_target(full_path: str) -> str | None:
        """若补上或去掉末尾斜杠后能匹配已注册接口路由，返回目标相对路径。

        避免兜底路由 {full_path:path} 抢在框架斜杠跳转之前把 /api/v1/novels 之类
        返回 404 JSON（前端 book-list 列表与新建书籍请求均不带尾斜杠）。
        """
        base = full_path.rstrip("/")
        candidates = ["/" + base + "/"] if not full_path.endswith("/") else ["/" + base]
        for target in candidates:
            if target.strip("/") and _known_path_methods(target):
                return target
        return None

    def _redirect_response(request, target: str) -> RedirectResponse:
        query = request.url.query
        url = target + (f"?{query}" if query else "")
        return RedirectResponse(url=url, status_code=307)

    @created.get("/{full_path:path}", include_in_schema=False)
    async def spa_fallback(request: Request, full_path: str):
        """SPA fallback — 仅 GET 未匹配路径返回 index.html；保留前缀 404 JSON；已有路径错方法 405。"""
        allowed = _known_path_methods("/" + full_path)
        if allowed:
            return _method_not_allowed(allowed)
        redirect_target = _slash_redirect_target(full_path)
        if redirect_target:
            return _redirect_response(request, redirect_target)
        if _is_reserved_spa_path(full_path):
            return JSONResponse({"error": "Not Found"}, status_code=404)
        # 上游新增的公开前端资源（fonts/images/boot-theme.js 等）缺失时不能落到 index.html
        if full_path in _FRONTEND_FILES or full_path.partition("/")[0] in _FRONTEND_DIRECTORIES:
            raise HTTPException(status_code=404, detail="Resource not found")
        backend_settings = getattr(created.state, "backend_settings", None)
        if backend_settings is not None:
            index_html = backend_settings.frontend_dir / "index.html"
        else:
            index_html = globals().get("_INDEX_HTML", _FRONTEND_DIR / "index.html")
        return FileResponse(str(index_html), media_type="text/html")

    @created.api_route(
        "/{full_path:path}",
        methods=["POST", "PUT", "PATCH", "DELETE"],
        include_in_schema=False,
    )
    async def non_get_fallback(request: Request, full_path: str):
        """非 GET 未匹配请求：已有路径错方法 405；保留前缀返回 404 JSON；其余 405（不再落到 index.html）。"""
        allowed = _known_path_methods("/" + full_path)
        if allowed:
            return _method_not_allowed(allowed)
        redirect_target = _slash_redirect_target(full_path)
        if redirect_target:
            return _redirect_response(request, redirect_target)
        if _is_reserved_spa_path(full_path):
            return JSONResponse({"error": "Not Found"}, status_code=404)
        return _method_not_allowed(allowed)


def create_app(app_settings: BackendSettings | None = None) -> FastAPI:
    """Create the FastAPI application while preserving the legacy module entry."""
    app_settings = app_settings or get_backend_settings()

    @asynccontextmanager
    async def lifespan(lifespan_app: FastAPI):
        _get_lifecycle().startup(len(lifespan_app.routes))
        try:
            yield
        finally:
            _get_lifecycle().shutdown()

    created = FastAPI(
        title="PlotPilot API",
        version=app_settings.release_version,
        description="PlotPilot（墨枢）AI 小说创作平台 API",
        redirect_slashes=True,
        lifespan=lifespan,
    )
    created.state.backend_settings = app_settings

    _register_frontend_resources(created, app_settings.frontend_dir)

    created.add_middleware(
        CORSMiddleware,
        allow_origins=list(app_settings.cors_origins),
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # 写作页首屏要拉 30MB+ JSON（结构树 12.7MB / knowledge 10MB / chapters 4MB），
    # 不压缩时公网链路上就是一直转圈。只压缩非流式响应，SSE 端点原样透传。
    from interfaces.api.middleware.selective_gzip import SelectiveGZipMiddleware

    created.add_middleware(SelectiveGZipMiddleware, minimum_size=1024, compresslevel=5)

    from interfaces.api.middleware.error_handler import add_error_handlers

    add_error_handlers(created)
    register_api_routes(created)

    @created.middleware("http")
    async def fix_redirect_host(request, call_next):
        response = await call_next(request)
        if response.status_code in (301, 307, 308):
            location = response.headers.get("location", "")
            if location and ("127.0.0.1" in location or "localhost" in location):
                from urllib.parse import urlparse, urlunparse

                parsed = urlparse(location)
                original_host = request.headers.get("x-forwarded-host") or request.headers.get("host", "")
                if not original_host or "127.0.0.1" in original_host or "localhost" in original_host:
                    referer = request.headers.get("referer", "")
                    if referer:
                        from urllib.parse import urlparse as _urlparse

                        ref_host = _urlparse(referer).netloc
                        if ref_host and "127.0.0.1" not in ref_host and "localhost" not in ref_host:
                            original_host = ref_host
                if original_host and "127.0.0.1" not in original_host and "localhost" not in original_host:
                    scheme = request.headers.get("x-forwarded-proto", request.url.scheme)
                    response.headers["location"] = urlunparse(
                        (scheme, original_host, parsed.path, parsed.params, parsed.query, parsed.fragment)
                    )
        return response

    @created.post("/internal/shutdown", include_in_schema=False)
    async def internal_shutdown(request: Request):
        _assert_internal_shutdown_localhost(request)
        threading.Thread(target=_internal_shutdown_after_response, daemon=True).start()
        return {"ok": True, "message": "shutting down"}

    @created.get("/")
    async def root():
        frontend_dir = globals().get("_FRONTEND_DIR", app_settings.frontend_dir)
        index_html = globals().get("_INDEX_HTML", frontend_dir / "index.html")
        if frontend_dir.exists() and index_html.exists():
            return FileResponse(str(index_html), media_type="text/html")
        return {"message": "PlotPilot API", "release": APP_RELEASE_VERSION}

    @created.get("/health")
    async def health_check():
        uptime = time.time() - STARTUP_TIME
        daemon_status = _get_daemon_manager().status()
        return {
            "status": "healthy",
            "version": APP_RELEASE_VERSION,
            "build_id": BACKEND_BUILD_ID,
            "uptime_seconds": round(uptime, 2),
            "daemon_process": {
                "running": daemon_status.running,
                "pid": daemon_status.pid,
            },
        }

    frontend_dir = app_settings.frontend_dir
    index_html = frontend_dir / "index.html"
    if frontend_dir.exists() and index_html.exists():
        _register_spa_fallback(created)

    return created


app = create_app(settings)

_LOOPBACK_HOSTS = ("127.0.0.1", "::1", "::ffff:127.0.0.1", "localhost")


def _is_loopback(host: str) -> bool:
    return (host or "").strip().lower() in _LOOPBACK_HOSTS


def _assert_local_request(request: Request) -> None:
    """仅允许本机直连请求。

    只查 request.client.host 不够：同机反向代理（nginx/caddy 等）转发进来的
    外网请求，client.host 同样是 127.0.0.1。代理若带了 X-Forwarded-For /
    X-Real-IP / Forwarded，则按代理给出的真实客户端地址再校验一次，
    只要不是回环地址就拒绝。
    """
    if not request.client:
        raise HTTPException(status_code=403, detail="forbidden")
    if not _is_loopback(request.client.host or ""):
        raise HTTPException(status_code=403, detail="forbidden")

    forwarded = ""
    xff = request.headers.get("x-forwarded-for", "")
    if xff:
        forwarded = xff.split(",")[0].strip()
    if not forwarded:
        forwarded = (request.headers.get("x-real-ip") or "").strip()
    if not forwarded:
        # RFC 7239 Forwarded: for=1.2.3.4;proto=https
        fwd = request.headers.get("forwarded", "")
        for part in fwd.split(";"):
            if part.strip().lower().startswith("for="):
                forwarded = part.split("=", 1)[1].strip().strip('"')
                break
    if forwarded and not _is_loopback(forwarded):
        raise HTTPException(status_code=403, detail="forbidden")


def _assert_internal_shutdown_localhost(request: Request) -> None:
    _assert_local_request(request)


def _internal_shutdown_after_response() -> None:
    """HTTP 响应已发出后再触发进程级退出，避免截断响应体。"""
    time.sleep(get_backend_lifecycle_settings().shutdown_response_delay_seconds)
    if os.name == "nt":
        _get_lifecycle().windows_forced_shutdown()
    os.kill(os.getpid(), signal.SIGINT)

# 守护进程进程管理（使用独立进程避免阻塞主事件循环）
_daemon_process = None
_daemon_stop_event = None

def _start_autopilot_daemon_thread():
    """兼容入口：启动自动驾驶守护进程。"""
    _get_daemon_manager().start()
    _sync_daemon_compat_state()


def _stop_autopilot_daemon_thread():
    """兼容入口：停止自动驾驶守护进程。"""
    _get_daemon_manager().stop()
    _sync_daemon_compat_state()


def restart_autopilot_daemon():
    """重启守护进程以拾取新的 LLM / 嵌入配置（跨进程 env 不可共享，必须重启）。"""
    _get_daemon_manager().restart()
    _sync_daemon_compat_state()


# HTTP 访问日志由 uvicorn.access 输出（与 uvicorn 默认格式一致：IP + 请求行 + 状态码）


# ── Windows CTRL+C 防卡死：看门狗线程 + atexit 双保险 ──
_shutdown_deadline: float | None = None


def _force_exit_watchdog() -> None:
    """看门狗线程：监控关闭流程，超时后强制 os._exit(0)。

    问题背景：
    - uvicorn 收到 SIGINT 后走优雅关闭（shutdown event → close_all → WAL checkpoint）
    - 但 Windows 下守护进程可能持有 DB 写锁，close_all 的 checkpoint 会无限等待
    - Intel Fortran runtime 也会拦截 CTRL+C（forrtl: error 200）
    - multiprocessing 子进程可能在 uvicorn join 时卡住

    解决方案：
    - 在 shutdown event 触发时启动看门狗，给优雅关闭一段配置化的时间
    - 超时后直接 os._exit(0)，确保进程能退出
    """
    global _shutdown_deadline
    if _shutdown_deadline is None:
        return
    settings = get_backend_lifecycle_settings()
    # 等待优雅关闭完成或超时
    while time.time() < _shutdown_deadline:
        remaining = _shutdown_deadline - time.time()
        time.sleep(min(settings.force_exit_watchdog_poll_seconds, max(remaining, 0.0)))
    # 超时，强制退出
    logger.warning("看门狗：优雅关闭超时（%.1fs），强制退出", settings.force_exit_timeout_seconds)
    logging.shutdown()
    os._exit(0)


def _start_force_exit_watchdog() -> None:
    """在关闭流程开始时启动看门狗线程。"""
    global _shutdown_deadline
    _shutdown_deadline = time.time() + get_backend_lifecycle_settings().force_exit_timeout_seconds
    t = threading.Thread(target=_force_exit_watchdog, daemon=True)
    t.start()


# atexit 钩子：确保无论哪种退出路径都能清理
import atexit as _atexit


def _atexit_shutdown_guard() -> None:
    """atexit 钩子：在 Python 正常退出时确保进程能终止。

    如果 uvicorn 的 shutdown event 已经处理了清理，这里什么也不做。
    如果是 os._exit 之外的退出路径（如 sys.exit），看门狗确保不会卡住。
    """
    _start_force_exit_watchdog()


_atexit.register(_atexit_shutdown_guard)


if os.name == "nt":
    # Windows: 注册 SIGBREAK 处理器（CTRL+BREAK 比 CTRL+C 更不容易被拦截）
    try:
        def _sigbreak_handler(signum, frame):
            logger.info("收到 SIGBREAK 信号，强制退出")
            _get_lifecycle().windows_forced_shutdown()

        signal.signal(signal.SIGBREAK, _sigbreak_handler)
    except (OSError, ValueError, AttributeError):
        pass  # SIGBREAK 仅 Windows，非主线程也无法注册


if __name__ == "__main__":
    import uvicorn
    # 与 cli.py / CLAUDE.md 保持一致：默认只监听回环，避免把无鉴权 API 暴露到局域网
    uvicorn.run(app, host="127.0.0.1", port=8005)
