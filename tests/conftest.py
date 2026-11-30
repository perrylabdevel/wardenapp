from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True, scope="session")
def _isolate_pid_file(tmp_path_factory: pytest.TempPathFactory):
    """Keep the suite's pid-file bookkeeping out of the real ``data/`` directory.

    Five test modules construct ``TestClient(app)`` as a context manager, which
    runs the real lifespan: startup writes ``data/server.pid`` and shutdown
    removes it. Run the suite while Warden is actually serving and the test
    process overwrites the live pid file with its own pid, then deletes it on
    the way out — after which ``server_status`` reports the running server as
    down and ``stop_server`` has nothing to stop.

    Pointing the path at a temp directory keeps the write/remove behaviour under
    test while leaving a live instance alone.
    """
    import app.main as main

    pid_path = tmp_path_factory.mktemp("pid") / "server.pid"
    original = main.pid_file_path
    original_close = main.close_interrupted_jobs
    main.pid_file_path = lambda config: Path(pid_path)
    # Same reason, one level up: startup marks every "running" job in the real
    # data/audit as interrupted. A suite run while a live import is in flight
    # on this machine would close that import's job out from under it.
    main.close_interrupted_jobs = lambda config: []
    try:
        yield pid_path
    finally:
        main.pid_file_path = original
        main.close_interrupted_jobs = original_close


@pytest.fixture(autouse=True, scope="session")
def _neutralize_install_security():
    """Keep the suite off the live install's *deployment* posture.

    `config.yaml` is tracked now, and it is a real install's configuration:
    Entra sign-in on, and `trusted_hosts` scoped to the tailnet name. Both are
    correct for the machine that serves Warden and wrong for a test process:

    * sign-in enabled makes startup demand `WARDEN_OIDC_CLIENT_SECRET`, which
      lives in `.env` and is deliberately not in the repo — so a fresh clone, a
      CI runner, or a second workstation cannot boot the app at all;
    * `trusted_hosts` without `testserver` makes every TestClient request fail
      the host check with `400 Invalid host header`, including `/api/livez`.

    Neither is a secret problem — `.env` stays out of git either way. It is a
    scope problem: how this install is *served* is not something a test asserting
    on job rows should inherit. Everything else in the file — domains, OUs,
    thresholds — is left exactly as committed, because tests do legitimately
    read it.

    The security suites that need sign-in on turn it on themselves through
    `tests/conftest_security.py`, which replaces the whole `security` block.
    """
    import app.main as main
    import app.security.runtime as runtime
    from app.config import load_yaml_config as real_load_yaml_config

    def load_for_tests(path):
        config = real_load_yaml_config(path)
        security = config.setdefault("security", {})
        security.setdefault("auth", {})["enabled"] = False
        web = security.setdefault("web", {})
        hosts = list(web.get("trusted_hosts") or [])
        # An empty list means "allow any host", so only extend a real one.
        if hosts and "testserver" not in hosts:
            web["trusted_hosts"] = [*hosts, "testserver"]
        return config

    originals = (main.load_yaml_config, runtime.load_yaml_config)
    main.load_yaml_config = load_for_tests
    runtime.load_yaml_config = load_for_tests
    runtime.reset()
    try:
        yield
    finally:
        main.load_yaml_config, runtime.load_yaml_config = originals
        runtime.reset()
