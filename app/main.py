from __future__ import annotations

import argparse
import logging
import os
import sys
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from app.api.banner_routes import router as banner_router
from app.api.routes import router
from app.api.sync_remediation_routes import router as sync_remediation_router
from app.ad.client import build_ad_config, tls_posture
from app.audit.logger import build_audit_logger
from app.config import ensure_data_dirs, load_yaml_config, project_root
from app.security import runtime as security_runtime
from app.security.middleware import SecurityMiddleware
from app.security.permissions import unclassified_routes
from app.security.routes import auth_api_router, auth_router
from app.security.settings import (
    SecurityConfigError,
    validate_auth_config,
    validate_proxy_trust,
    validate_server_binding,
)
from app.server_process import (
    ensure_port_available,
    pid_file_path,
    remove_pid_file,
    server_status,
    stop_server,
    write_pid_file,
)

static_dir = project_root() / "app" / "static"

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")


def registered_api_routes(application: FastAPI) -> list[tuple[str, str]]:
    """(METHOD, path) for every route in the OpenAPI schema.

    The generated schema is the stable way to enumerate routes across FastAPI
    versions; mounts and non-schema routes are classified by hand instead.
    """
    try:
        schema = application.openapi()
    except Exception:  # pragma: no cover - schema generation should not block boot
        return []
    return [
        (method.upper(), path)
        for path, operations in (schema.get("paths") or {}).items()
        for method in operations
        if method.lower() in {"get", "post", "put", "patch", "delete"}
    ]


def apply_security_startup_checks(config: dict) -> list[str]:
    """Install the security config and refuse to serve an unsafe configuration.

    Raises SecurityConfigError when the listener is exposed beyond loopback
    without an acknowledged exception, or when OIDC is enabled but incomplete.
    """
    warnings = validate_server_binding(config)
    security = security_runtime.configure(config)
    warnings.extend(validate_auth_config(security))
    warnings.extend(validate_proxy_trust(config, security))
    warnings.extend(
        f"Route {method} {path} has no authorization classification and will be denied."
        for method, path in unclassified_routes(registered_api_routes(app))
    )
    for warning in warnings:
        logging.getLogger("warden.security").warning(warning)
    return warnings


def log_ldap_tls_posture(config: dict) -> None:
    """Say at startup whether DC certificates are verified, every time.

    Running unverified is allowed while the CA is being put in place, but it
    is not a state to forget about, so it goes in the service log on every
    start — and as an error when verification is on but cannot work.
    """
    log = logging.getLogger("warden.ldap")
    try:
        posture = tls_posture(build_ad_config(config))
    except Exception:
        log.exception("Could not read the ad: section to report certificate verification")
        return
    if not posture["verified"]:
        log.warning("%s", posture["detail"])
    for problem in posture["problems"]:
        log.error("ad.tls: %s", problem)


def close_interrupted_jobs(config: dict) -> list[str]:
    """Mark jobs the previous process left "running" as interrupted.

    Background work dies with the process that ran it. Before this, such a job
    read "running" for ever: the badge never cleared, a polling browser waited
    on it, and it could not be deleted. Best effort — a job store that cannot
    be read must not keep the server from starting.
    """
    try:
        closed = build_audit_logger(config, project_root()).mark_interrupted_jobs()
    except Exception:
        logging.getLogger("warden").exception("Could not close out interrupted jobs at startup")
        return []
    if closed:
        logging.getLogger("warden").warning(
            "Marked %d job(s) interrupted by the last shutdown: %s", len(closed), ", ".join(closed)
        )
    return closed


def create_app() -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        config = load_yaml_config(project_root() / "config.yaml")
        ensure_data_dirs(config)
        apply_security_startup_checks(config)
        pid_path = pid_file_path(config)
        write_pid_file(pid_path, os.getpid())
        _app.state.started_at = time.time()
        # Identifies this process to a restart poller. A random value rather than
        # a timestamp or PID because /api/livez is anonymous: "it changed" is the
        # whole question, and nothing about uptime or the host need be answerable
        # by an unauthenticated caller.
        _app.state.boot_id = uuid.uuid4().hex
        close_interrupted_jobs(config)
        log_ldap_tls_posture(config)
        try:
            yield
        finally:
            remove_pid_file(pid_path)

    application = FastAPI(title="Warden", version="0.1.0", lifespan=lifespan)
    application.include_router(router)
    application.include_router(sync_remediation_router, prefix="/api")
    application.include_router(banner_router)
    application.include_router(auth_router)
    application.include_router(auth_api_router)
    application.add_middleware(
        SecurityMiddleware, config_provider=security_runtime.security_config
    )
    application.mount("/static", StaticFiles(directory=static_dir), name="static")
    docs_dir = project_root() / "docs"
    if docs_dir.is_dir():
        application.mount("/docs", StaticFiles(directory=docs_dir), name="docs")

    #: Assets whose content is tied to a filename that changes when they do —
    #: vendored builds, fonts, the brand mark. Safe to keep forever.
    IMMUTABLE_STATIC_PREFIXES = ("/static/vendor/", "/static/fonts/")
    IMMUTABLE_STATIC_SUFFIXES = (".woff", ".woff2", ".ttf", ".png", ".jpg", ".svg")

    @application.middleware("http")
    async def cache_static_assets(request, call_next):
        response = await call_next(request)
        path = request.url.path
        if not path.startswith("/static/"):
            return response

        # Source we edit — JS, CSS, HTML — must revalidate. It used to be served
        # `immutable` for a year and cache-busted by hand: fourteen ?v= numbers
        # spread across index.html and every import site, one of them bumped 77
        # times. Miss one and that module is pinned in an operator's browser
        # forever, running against restarted server code, with no error to show
        # for it. StaticFiles already sends ETag and Last-Modified, so
        # revalidation costs a 304 and the whole class of bug goes away.
        immutable = path.startswith(IMMUTABLE_STATIC_PREFIXES) or path.endswith(
            IMMUTABLE_STATIC_SUFFIXES
        )
        response.headers["Cache-Control"] = (
            "public, max-age=31536000, immutable" if immutable else "no-cache"
        )
        return response

    @application.get("/favicon.ico", include_in_schema=False)
    def favicon() -> FileResponse:
        # Browsers request /favicon.ico unprompted; serve the SVG brand mark
        # (Content-Type wins over the .ico extension) instead of a 404.
        return FileResponse(
            static_dir / "favicon.svg",
            media_type="image/svg+xml",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @application.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        html_path = static_dir / "index.html"
        return HTMLResponse(
            html_path.read_text(encoding="utf-8"),
            headers={"Cache-Control": "no-cache"},
        )

    return application


app = create_app()


def start_server() -> None:
    import uvicorn

    config = load_yaml_config(project_root() / "config.yaml")
    server_cfg = config.get("server", {})
    host = server_cfg.get("host", "127.0.0.1")
    port = int(server_cfg.get("port", 8080))
    auto_stop = server_cfg.get("auto_stop_existing", True)

    # Fail before binding, not after the socket is already open.
    apply_security_startup_checks(config)

    stopped_pid = ensure_port_available(host, port, auto_stop_existing=auto_stop)
    if stopped_pid:
        print(f"Stopped previous Warden instance (PID {stopped_pid}).", flush=True)

    print(f"Starting Warden at http://{host}:{port}", flush=True)
    print("Stop with: python -m app.main stop", flush=True)

    uvicorn.run(
        "app.main:app",
        host=host,
        port=port,
        reload=False,
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Warden server")
    parser.add_argument(
        "command",
        nargs="?",
        default="start",
        choices=["start", "stop", "status"],
        help="start (default), stop, or status",
    )
    args = parser.parse_args(argv)
    config = load_yaml_config(project_root() / "config.yaml")

    if args.command == "stop":
        if stop_server(config):
            print("Warden stopped.")
        else:
            print("No running Warden instance found.")
        return

    if args.command == "status":
        status = server_status(config)
        if status["running"]:
            print(f"Running on {status['host']}:{status['port']} (PID {status['listener_pid']})")
        else:
            print(f"Not running on {status['host']}:{status['port']}")
        if status["listener_command"]:
            print(f"Listener: {status['listener_command']}")
        return

    try:
        start_server()
    except (RuntimeError, SecurityConfigError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
