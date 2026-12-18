"""Starting other programs without a window flashing up on Windows.

The service runs under pythonw.exe, which has no console. A console program
it starts, git above all, then gets a console window of its own, which
opens and closes on every page view. `hidden()` asks Windows for none; it is
for children whose output is captured or discarded. A child that reads the
user's terminal or prints into it (pip in `install`, the command of
`waterrise run`) keeps its parent's console and takes no flag.
"""

from __future__ import annotations

import os

CREATE_NO_WINDOW = 0x08000000      # subprocess has the name on Windows only
# The real platform, not dirs.WINDOWS: tests make waterrise use Windows' paths
# on Linux, where a child with creationflags is refused.
WINDOWS = os.name == "nt"


def hidden() -> dict:
    """Popen keyword arguments for a child with no console window on Windows;
    nothing elsewhere (POSIX refuses creationflags)."""
    return {"creationflags": CREATE_NO_WINDOW} if WINDOWS else {}


# ---- a process and all it starts, ended together (Windows)
#
# Windows has no process groups to signal: an app started without a console
# (CREATE_NO_WINDOW) hears no CTRL_BREAK, and taskkill /T may be refused
# ("Access denied") in a service's or an SSH session's job. A job object holds
# the shell and every process it starts, and TerminateJobObject ends them all
# (found in the Windows VM, p-waaxaw s8-2). The child starts suspended, joins
# the job, then runs, so nothing it starts is outside the job.

CREATE_SUSPENDED = 0x00000004


def _kernel():
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k.AssignProcessToJobObject.restype = wintypes.BOOL
    k.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k.TerminateJobObject.restype = wintypes.BOOL
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    return k


def suspended() -> int:
    """The creationflags bit that starts a child suspended, for adopt(); 0 off Windows."""
    return CREATE_SUSPENDED if WINDOWS else 0


def adopt(proc) -> int | None:
    """Put a child started with suspended() in a job of its own, then let it
    run; the job's handle, or None (off Windows, or if Windows refused: then
    it runs anyway, outside a job)."""
    if not WINDOWS:
        return None
    import ctypes
    k = _kernel()
    handle = int(proc._handle)
    job = k.CreateJobObjectW(None, None)
    if job and not k.AssignProcessToJobObject(job, handle):
        k.CloseHandle(job)
        job = None
    ntdll = ctypes.WinDLL("ntdll")
    ntdll.NtResumeProcess.argtypes = [ctypes.c_void_p]
    ntdll.NtResumeProcess(handle)
    return job or None


def end_job(job: int | None) -> bool:
    """End every process in the job, and let go of it; whether there was one."""
    if not job:
        return False
    k = _kernel()
    k.TerminateJobObject(job, 1)
    k.CloseHandle(job)
    return True
