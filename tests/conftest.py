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
    main.pid_file_path = lambda config: Path(pid_path)
    try:
        yield pid_path
    finally:
        main.pid_file_path = original
