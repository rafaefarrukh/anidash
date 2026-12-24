"""The background process: API server + scheduler in threads, tray icon on the main thread."""
import contextlib
import logging
import logging.handlers
import os
import signal
import sys
import threading
import time

import httpx
import psutil

from . import APP, __version__, paths, runtime

log = logging.getLogger("anidash")


def setup_logging() -> None:
    for name in ("stdout", "stderr"):  # windowed PyInstaller builds have no console streams
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w"))  # noqa: SIM115  lives as long as the process
    paths.LOG_DIR.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    fh = logging.handlers.RotatingFileHandler(paths.LOG_DIR / "anidash.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    root = logging.getLogger()
    root.handlers[:] = [fh, sh]
    root.setLevel(logging.INFO)
    for noisy in ("apscheduler", "httpx", "httpcore", "qbittorrentapi", "uvicorn.access", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _v1_active() -> bool:
    """v1 ran as a systemd user service on :8787; running both would download everything twice."""
    if sys.platform == "win32" or not paths.V1_UNIT.exists():
        return False
    h = runtime.probe(8787, timeout=0.5)
    return bool(h) and h.get("app") != APP


def _hand_over(open_window: bool) -> int | None:
    """Another process holds the instance lock. Same code: ask it to show its window and exit (0, or 1 if it never
    answers). Older code (anidash was reinstalled while running): ask it to quit and take over (None = we hold the lock)."""
    for _ in range(80):  # 20 s: one that is just quitting may take up to 17
        live = runtime.running()
        if live:
            break
        if runtime.acquire_lock():  # it was on its way out
            return None
        time.sleep(0.25)
    else:
        log.error("another anidash is starting but never came up; see %s", paths.LOG_DIR)
        return 1
    if live.get("build") == runtime.build_id():
        if open_window:
            try:
                runtime.call("POST", "/api/ui/show", live)
            except httpx.HTTPError as e:
                log.error("the running anidash did not open its window: %s", e)
                return 1
        return 0
    log.info("replacing the running anidash %s (pid %s) with this install", live.get("build") or live.get("version"), live.get("pid"))
    with contextlib.suppress(httpx.HTTPError):
        runtime.call("POST", "/api/app/quit", live)
    for _ in range(120):  # it saves torrent resume data before it exits
        if runtime.acquire_lock() and not psutil.pid_exists(live["pid"]):  # the pid: its lock may be in the old place
            return None
        time.sleep(0.25)
    log.error("the old anidash (pid %s) did not quit; quit it from its tray icon and start anidash again", live.get("pid"))
    return 1


def run(tray: bool = True, open_window: bool = False) -> int:
    paths.ensure()
    setup_logging()
    # second launch: show the running instance's window instead (up to 2.1.0rc1 its lock was elsewhere, so ask too)
    if not runtime.acquire_lock() or runtime.running():
        handed = _hand_over(open_window)
        if handed is not None:
            return handed
    if sys.platform != "win32":
        from . import autostart
        autostart.install_desktop_entry()
        autostart.refresh()

    import uvicorn

    from . import api, db, engine, scheduler, ui
    db.init()
    port = runtime.free_port(int(db.setting("port") or 8787))
    token = runtime.new_token()
    api.configure(port, token)
    if _v1_active():
        api.STATE["v1_conflict"] = True
        scheduler.paused.set()
        log.error("anidash v1 is still running (systemd). Automation is paused until it is stopped: "
                  "systemctl --user disable --now anidash.service anidash-kick.timer")

    config = uvicorn.Config(api.app, host="127.0.0.1", port=port, log_level="warning", access_log=False, lifespan="on",
                            timeout_graceful_shutdown=2)  # a slow request must not hold up Quit
    server = uvicorn.Server(config)
    t = threading.Thread(target=server.run, name="api", daemon=True)
    t.start()
    for _ in range(200):
        if server.started:
            break
        if not t.is_alive():
            log.error("API server failed to start")
            return 1
        time.sleep(0.05)
    runtime.write(port, token)
    log.info("anidash %s listening on http://127.0.0.1:%d", __version__, port)
    threading.Thread(target=_start_engine, name="engine-start", daemon=True).start()  # resumes saved torrents
    warm = threading.Timer(20, api.prefetch_mylist)  # after the start-up jobs' AniList calls
    warm.daemon = True
    warm.start()

    def shutdown(*_):
        ui.request_quit()

    def exit_soon():  # some tray backends ignore stop() when they never docked; don't hang on Quit
        def force():
            server.should_exit = True
            runtime.clear()
            log.info("anidash stopped (forced)")
            os._exit(0)
        timer = threading.Timer(12, force)  # leaves time to save torrent resume data
        timer.daemon = True
        timer.start()
    ui._on_quit.append(exit_soon)

    hup = getattr(signal, "SIGHUP", None)  # its terminal was closed; ignored under nohup, and stays so
    for sig in (signal.SIGINT, signal.SIGTERM, *([hup] if hup and signal.getsignal(hup) != signal.SIG_IGN else [])):
        with contextlib.suppress(ValueError, OSError):
            signal.signal(sig, shutdown)

    if open_window or not db.setting("setup_done"):
        ui.open_window()
    try:
        if not (tray and _tray_run()):
            while not ui.quit_event.wait(1):
                pass
    finally:
        scheduler.stop()
        server.should_exit = True
        t.join(timeout=10)
        engine.close()  # saves resume data
        runtime.clear()
        log.info("anidash stopped")
    return 0


def _start_engine() -> None:
    from . import engine, jobs
    try:
        jobs.check_library()  # torrents only start once their folder is known to be there
    except Exception:
        log.exception("library check failed")
    try:
        engine.get()
    except Exception:
        log.exception("download engine failed to start")


def _tray_run() -> bool:
    from . import tray
    return tray.run()
