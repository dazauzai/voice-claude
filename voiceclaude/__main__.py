import argparse
import logging
import os
import sys
import threading
import time

from . import config, paths, testing


def end_soon(seconds: float = 10.0, code: int = 0) -> threading.Timer:
    """The window has closed (code 0) or stopped on an error (code 1): end the process even if a sound-card call never
    returns. A stuck PortAudio write would keep it alive, holding the window mutex, and standby would never listen
    again."""
    def end():
        logging.warning("still running %.0f s after the window %s; ending the process", seconds,
                        "stopped on an error" if code else "closed")
        logging.shutdown()
        os._exit(code)
    t = threading.Timer(seconds, end)
    t.daemon = True
    t.start()
    return t


def tell(text: str) -> None:
    """In a box of Windows' own: there is no window of ours, and pythonw has no console."""
    if testing.under_test_runner():
        return
    import ctypes
    ctypes.windll.user32.MessageBoxW(None, text, "voice-claude", 0x10010)  # MB_ICONERROR | MB_SETFOREGROUND


def cannot_start(text: str, by_alarm: bool) -> None:
    """Said in a box, unless the alarm has opened us: nobody is there, and it is tried again for the next 定时任务."""
    if not by_alarm:
        tell(text)
    from . import alarm
    alarm.start(time.time() + (alarm.AHEAD if by_alarm else 0.0))
    sys.exit(1)


def main():
    ap = argparse.ArgumentParser(prog="voiceclaude")
    ap.add_argument("--woken", action="store_true", help="started by the wake word: listen as soon as it is ready")
    ap.add_argument("--standby", action="store_true", help="started by standby: go back to it after a few idle minutes")
    ap.add_argument("--classic", action="store_true", help="open the small classic window instead of the workbench")
    ap.add_argument("--alarm", action="store_true", help="started by voiceclaude.alarm: a scheduled task is due; stays minimised")
    args, _ = ap.parse_known_args()
    from .standby import WINDOW_MUTEX, hold_mutex, standby_running
    window_mutex = hold_mutex(WINDOW_MUTEX, exclusive=args.alarm)  # kept for the process's life: standby leaves the mic alone
    if args.alarm and window_mutex is None:
        return  # another window has been opened in this very moment: it does what is due
    handlers: list[logging.Handler] = [logging.FileHandler(config.ROOT / "voice-claude.log", encoding="utf-8")]
    if sys.stdout is not None:  # pythonw (run.bat) has no console; the log file is enough
        handlers.insert(0, logging.StreamHandler(sys.stdout))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", handlers=handlers)
    logging.getLogger("sherpa_onnx").setLevel(logging.WARNING)
    LauncherApp, why = None, ""
    if not args.classic and not args.standby:  # the wake word opens the small window
        try:
            from . import workbench
            why = workbench.unavailable()
            if not why:
                LauncherApp = workbench.WorkbenchApp
        except Exception as e:
            why = f"工作台打不开：{e}。退出 voice-claude，{paths.repair_hint()}。"
            logging.warning("the workbench does not load", exc_info=True)
        if why:
            logging.warning("the small window opens instead: %s", why)
    if LauncherApp is None:
        try:
            from .app import App as LauncherApp
        except Exception as e:
            logging.exception("startup failed")
            cannot_start(f"启动失败：{e}\n{paths.repair_hint()}。", args.alarm)
    from . import notify
    notify.name_the_app()
    try:
        cfg = config.load()
    except Exception as e:  # a hand-edited config: tomllib errors carry the line and column
        msg = (f"配置文件有错误：{e}\n文件：{config.user_config_path()}\n"
               "请修正后重新启动。（文字值要加英文引号，例如 key = \"left ctrl\"）")
        logging.error(msg)
        cannot_start(msg, args.alarm)
    failed, app = False, None
    try:
        app = LauncherApp(cfg, woken=args.woken, from_standby=args.standby or args.alarm and standby_running(), by_alarm=args.alarm)
        if why:
            app._note(why)
        app.run()
    except BaseException as e:  # pythonw has no stderr: the traceback goes to the log (Ctrl+C in a console included)
        failed = True
        logging.exception("the window stopped on an error")
        # after a wake word nobody may be there to close the box, and the watchdog waits for the process to end
        if isinstance(e, Exception) and not (args.standby or args.alarm or os.environ.get("VOICECLAUDE_BOOT_ID")):
            tell(f"窗口出错，已经关闭：{e}\n日志：{config.ROOT / 'voice-claude.log'}")
        raise
    finally:  # also when the window never closed its sound streams
        end_soon(code=1 if failed else 0)
        from . import alarm
        alarm.start(getattr(app, "served_until", 0.0) or time.time() + (alarm.AHEAD if args.alarm else 0.0))  # (one try for each due time)


if __name__ == "__main__":
    main()
