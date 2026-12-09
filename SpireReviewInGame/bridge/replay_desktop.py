"""Launch the replay worker through Windows Explorer instead of the game process."""
from __future__ import annotations

import base64
from contextlib import suppress
import ctypes
import json
from pathlib import Path
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

CONNECT_TIMEOUT = 25
REQUEST_TIMEOUT = 65
SHUTDOWN_TIMEOUT = 10


def launch_through_explorer(executable, arguments, directory):
    # Find the desktop view's Application so ShellExecute runs in Explorer.
    # Creating Shell.Application and launching directly would use the caller.
    try:
        import pythoncom
        import pywintypes
        import win32com.client
        from win32com.client import VARIANT
        from win32com.shell import shellcon
    except ImportError:
        launch_through_powershell(executable, arguments, directory)
        return

    try:
        pythoncom.CoInitialize()
        try:
            windows = win32com.client.dynamic.Dispatch(pythoncom.CoCreateInstance(
                pywintypes.IID("{9BA05972-F6A8-11CF-A442-00A0C90A8F39}"), None,
                pythoncom.CLSCTX_LOCAL_SERVER, pythoncom.IID_IDispatch))
            handle = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
            empty = VARIANT(pythoncom.VT_EMPTY, None)
            desktop = windows.FindWindowSW(empty, empty, shellcon.SWC_DESKTOP, handle, shellcon.SWFO_NEEDDISPATCH)
            desktop.Document.Application.ShellExecute(str(executable), subprocess.list2cmdline(arguments),
                                                      str(directory), "open", 0)
        finally:
            pythoncom.CoUninitialize()
    except (pywintypes.com_error, AttributeError) as exc:
        try:
            launch_through_powershell(executable, arguments, directory)
        except (subprocess.SubprocessError, OSError):
            raise RuntimeError(f"资源管理器未能启动桌面重放程序（0x{getattr(exc, 'hresult', 0) & 0xffffffff:08X}）") from None


def launch_through_powershell(executable, arguments, directory):
    script = """
        $ErrorActionPreference = 'Stop'
        $shell = New-Object -ComObject Shell.Application
        $window = 0
        $desktop = $shell.Windows().FindWindowSW(0, $null, 8, [ref]$window, 1)
        $desktop.Document.Application.ShellExecute(
            $env:SPIRE_REPLAY_PYTHON, $env:SPIRE_REPLAY_ARGUMENTS, $env:SPIRE_REPLAY_DIRECTORY, 'open', 0)
    """
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command", script],
                   env={**os.environ, "SPIRE_REPLAY_PYTHON": str(executable),
                        "SPIRE_REPLAY_ARGUMENTS": subprocess.list2cmdline(arguments),
                        "SPIRE_REPLAY_DIRECTORY": str(directory)},
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   creationflags=subprocess.CREATE_NO_WINDOW, check=True, timeout=15)


def send(path, message):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(message), encoding="utf-8")
    until = monotonic() + 2
    while True:
        try:
            temp.replace(path)
            return
        except PermissionError:
            if monotonic() >= until:
                raise
            sleep(0.015)


def receive(path, timeout, stop=None):
    until = monotonic() + timeout
    while path.parent.is_dir() and (stop is None or not stop.exists()):
        try:
            data = path.read_bytes()
            path.unlink()
        except (FileNotFoundError, PermissionError) as error:
            if monotonic() >= until:
                if isinstance(error, PermissionError):
                    raise
                return None
            sleep(0.015)
        else:
            return json.loads(data)
    return None


class DesktopReplay:
    def __init__(self, directory):
        self.directory = directory
        self.job = None
        self.ready = False
        self.failed = False
        self.error = ""

    def _start(self):
        self.job = TemporaryDirectory(prefix="spire-review-desktop-")
        workspace = Path(self.job.name)
        self.inbox = workspace / "request.json"
        self.outbox = workspace / "response.json"
        interpreter = Path(sys.executable).with_name("pythonw.exe")
        launch_through_explorer(interpreter,
                                ["-B", str(Path(__file__).resolve()), self.job.name, str(self.directory)],
                                workspace.parent)
        info = receive(self.outbox, CONNECT_TIMEOUT)
        if info is None:
            raise RuntimeError("桌面重放程序启动超时")
        if not info.get("ready"):
            raise RuntimeError(info.get("error") or "桌面重放程序未就绪")
        self.ready = True

    def request(self, file, actions, flags, fork=-1, seed=0):
        if self.failed:
            raise RuntimeError(self.error)
        try:
            if self.job is None:
                self._start()
            send(self.inbox, [str(file), actions, flags, fork, seed])
            result = receive(self.outbox, REQUEST_TIMEOUT)
            if result is None:
                raise RuntimeError("桌面重放程序未返回结果")
            if result.get("error"):
                raise RuntimeError(result["error"])
            self.evidence = result.get("evidence")
            return base64.b64decode(result["frame"], validate=True) if result.get("frame") else None
        except (EOFError, OSError, ValueError, RuntimeError) as exc:
            self._fail(str(exc))
        except Exception as exc:
            self._fail(f"桌面重放程序启动失败（{type(exc).__name__}）")

    def _fail(self, message):
        self.failed = True
        self.error = message or "桌面重放程序提前退出"
        with suppress(OSError, RuntimeError):
            self.close()
        raise RuntimeError(self.error) from None

    def close(self):
        job, self.job = self.job, None
        if job is None:
            return
        workspace = Path(job.name)
        try:
            if self.ready:
                (workspace / "stop").touch()
                if receive(workspace / "closed.json", SHUTDOWN_TIMEOUT) is None:
                    raise RuntimeError("等待桌面重放进程释放文件超时")
        finally:
            self.ready = False
            with suppress(OSError):
                job.cleanup()


def worker(job, directory):
    from room_replay import ReplayProcess

    replay = ReplayProcess(Path(directory))
    workspace = Path(job)
    inbox = workspace / "request.json"
    outbox = workspace / "response.json"
    stop = workspace / "stop"
    try:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.SetErrorMode(0x0001 | 0x0002 | 0x8000)
        kernel.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
        kernel.GetModuleHandleW.restype = ctypes.c_void_p
        if kernel.GetModuleHandleW("gameoverlayrenderer64.dll"):
            send(outbox, {"error": "桌面重放程序仍加载了 Steam 游戏内覆盖层"})
            return
        send(outbox, {"ready": True})
        while (command := receive(inbox, 90, stop)) is not None:
            path, actions, flags, fork, seed = command
            try:
                data = replay.request(Path(path), actions, flags, fork, seed)
            except RuntimeError as exc:
                send(outbox, {"error": str(exc)})
                return
            send(outbox, {"frame": base64.b64encode(data).decode("ascii") if data else None, "evidence": replay.evidence})
    except (OSError, EOFError):
        return
    finally:
        replay.close()
        # A native process can keep the installer staging directory locked on Windows.
        # Acknowledge shutdown only after it has exited and released the runtime DLLs.
        with suppress(OSError):
            send(workspace / "closed.json", {"closed": True})


if __name__ == "__main__":
    worker(*sys.argv[1:])
