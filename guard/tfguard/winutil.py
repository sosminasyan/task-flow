"""Windows API helpers via ctypes (owner SID, no-follow open, priority, processes, ACL).

Every function degrades gracefully on non-Windows so that pure-logic tests still run.
"""
from __future__ import annotations

import os
import subprocess
import sys

from .util import FILE_ATTRIBUTE_DIRECTORY, FILE_ATTRIBUTE_REPARSE_POINT, is_within

IS_WIN = os.name == "nt"

SID_SYSTEM = "S-1-5-18"
SID_ADMINS = "S-1-5-32-544"
SID_USERS = "S-1-5-32-545"

CREATE_NO_WINDOW = 0x08000000

if IS_WIN:
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _adv = ctypes.WinDLL("advapi32", use_last_error=True)
    _shell32 = ctypes.WinDLL("shell32", use_last_error=True)

    GENERIC_READ = 0x80000000
    FILE_SHARE_ALL = 0x1 | 0x2 | 0x4
    OPEN_EXISTING = 3
    FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
    FILE_FLAG_SEQUENTIAL_SCAN = 0x08000000
    INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value

    class _FILETIME(ctypes.Structure):
        _fields_ = [("lo", wintypes.DWORD), ("hi", wintypes.DWORD)]

    class _BHFI(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD),
            ("ftCreationTime", _FILETIME),
            ("ftLastAccessTime", _FILETIME),
            ("ftLastWriteTime", _FILETIME),
            ("dwVolumeSerialNumber", wintypes.DWORD),
            ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD),
            ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD),
            ("nFileIndexLow", wintypes.DWORD),
        ]

    _k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                 wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    _k32.CreateFileW.restype = wintypes.HANDLE
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CloseHandle.restype = wintypes.BOOL
    _k32.GetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.POINTER(_BHFI)]
    _k32.GetFileInformationByHandle.restype = wintypes.BOOL
    _k32.GetFinalPathNameByHandleW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
    _k32.GetFinalPathNameByHandleW.restype = wintypes.DWORD
    _k32.LocalFree.argtypes = [ctypes.c_void_p]
    _k32.LocalFree.restype = ctypes.c_void_p
    _k32.GetCurrentProcess.restype = wintypes.HANDLE
    _k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _k32.SetPriorityClass.restype = wintypes.BOOL
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _k32.TerminateProcess.restype = wintypes.BOOL
    _k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD)]
    _k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    _adv.GetNamedSecurityInfoW.argtypes = [wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD,
                                           ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
                                           ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
                                           ctypes.POINTER(ctypes.c_void_p)]
    _adv.GetNamedSecurityInfoW.restype = wintypes.DWORD
    _adv.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    _adv.ConvertSidToStringSidW.restype = wintypes.BOOL


def _extended(path: str) -> str:
    p = os.path.abspath(path)
    if p.startswith("\\\\?\\"):
        return p
    if p.startswith("\\\\"):
        return "\\\\?\\UNC\\" + p[2:]
    return "\\\\?\\" + p


def _strip_extended(p: str) -> str:
    if p.startswith("\\\\?\\UNC\\"):
        return "\\\\" + p[8:]
    if p.startswith("\\\\?\\"):
        return p[4:]
    return p


# ---------------------------------------------------------------- owner SID
def get_owner_sid(path: str) -> str | None:
    """Owner SID string of a file/dir via GetNamedSecurityInfoW."""
    if not IS_WIN:
        try:
            return f"uid-{os.lstat(path).st_uid}"
        except OSError:
            return None
    owner = ctypes.c_void_p()
    psd = ctypes.c_void_p()
    rc = _adv.GetNamedSecurityInfoW(path, 1, 1, ctypes.byref(owner), None, None, None, ctypes.byref(psd))
    if rc != 0:
        raise OSError(rc, f"GetNamedSecurityInfoW failed ({rc})", path)
    try:
        s = wintypes.LPWSTR()
        if not _adv.ConvertSidToStringSidW(owner, ctypes.byref(s)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return s.value
        finally:
            _k32.LocalFree(ctypes.cast(s, ctypes.c_void_p))
    finally:
        _k32.LocalFree(psd)


def is_admin() -> bool:
    if not IS_WIN:
        return hasattr(os, "geteuid") and os.geteuid() == 0
    try:
        return bool(_shell32.IsUserAnAdmin())
    except Exception:
        return False


# ---------------------------------------------------------------- safe open
class SafeFile:
    """Read-only file object opened without following a final reparse point.

    Attributes: f (binary file), nlink, identity (volume, index).
    """

    def __init__(self, f, nlink: int, identity):
        self.f = f
        self.nlink = nlink
        self.identity = identity

    def read(self, n: int = -1) -> bytes:
        return self.f.read(n)

    def close(self) -> None:
        self.f.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def safe_open_read(path: str, root_real: str | None = None) -> SafeFile:
    """Open file for reading; refuse reparse points and anything resolving outside root_real.

    Intermediate components swapped for junctions (TOCTOU) are detected through
    GetFinalPathNameByHandleW: the real opened path must stay within root_real.
    """
    if not IS_WIN:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        st = os.fstat(fd)
        return SafeFile(os.fdopen(fd, "rb"), st.st_nlink, (st.st_dev, st.st_ino))
    h = _k32.CreateFileW(_extended(path), GENERIC_READ, FILE_SHARE_ALL, None, OPEN_EXISTING,
                         FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_SEQUENTIAL_SCAN, None)
    if h == INVALID_HANDLE_VALUE or h is None:
        err = ctypes.get_last_error()
        e = ctypes.WinError(err)
        if err in (32, 33):  # sharing / lock violation
            raise PermissionError(e.errno, str(e), path)
        raise OSError(e.errno, str(e), path)
    try:
        info = _BHFI()
        if not _k32.GetFileInformationByHandle(h, ctypes.byref(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        if info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT:
            raise OSError(f"reparse point refused: {path}")
        if info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY:
            raise IsADirectoryError(path)
        if root_real:
            final = _final_path(h)
            if final is None or not is_within(final, root_real):
                raise OSError(f"path resolves outside project root: {path}")
        fd = msvcrt.open_osfhandle(h, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        _k32.CloseHandle(h)
        raise
    identity = (info.dwVolumeSerialNumber, info.nFileIndexHigh, info.nFileIndexLow)
    return SafeFile(os.fdopen(fd, "rb"), int(info.nNumberOfLinks), identity)


def _final_path(h) -> str | None:
    size = 1024
    while True:
        buf = ctypes.create_unicode_buffer(size)
        n = _k32.GetFinalPathNameByHandleW(h, buf, size, 0)
        if n == 0:
            return None
        if n < size:
            return _strip_extended(buf.value)
        size = n + 1


def file_identity(path: str, root_real: str | None = None):
    with safe_open_read(path, root_real) as sf:
        return sf.identity


# ---------------------------------------------------------------- priority / processes
def set_background_priority() -> None:
    if not IS_WIN:
        try:
            os.nice(19)
        except Exception:
            pass
        return
    hp = _k32.GetCurrentProcess()
    _k32.SetPriorityClass(hp, 0x00000040)  # IDLE_PRIORITY_CLASS
    _k32.SetPriorityClass(hp, 0x00100000)  # PROCESS_MODE_BACKGROUND_BEGIN (CPU, I/O, memory)


def process_image(pid: int) -> str | None:
    if not IS_WIN:
        return None
    h = _k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(1024)
        if not _k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return None
        return buf.value
    finally:
        _k32.CloseHandle(h)


def kill_process(pid: int, image_must_contain: str = "python") -> bool:
    """Terminate pid only if its image name looks like expected (guards against PID reuse)."""
    if not IS_WIN or not pid:
        return False
    img = process_image(pid)
    if not img or image_must_contain.lower() not in os.path.basename(img).lower():
        return False
    h = _k32.OpenProcess(0x0001 | 0x1000, False, pid)  # PROCESS_TERMINATE
    if not h:
        return False
    try:
        return bool(_k32.TerminateProcess(h, 1))
    finally:
        _k32.CloseHandle(h)


# ---------------------------------------------------------------- ACL
def _sysexe(name: str) -> str:
    root = os.environ.get("SystemRoot", r"C:\Windows")
    return os.path.join(root, "System32", name)


def secure_backup_dir(path: str, owner_sid: str | None) -> None:
    """Disable inheritance; SYSTEM:F, Administrators:F, project owner: RX; owner -> Administrators."""
    if not IS_WIN:
        return
    grants = [f"*{SID_SYSTEM}:(OI)(CI)F", f"*{SID_ADMINS}:(OI)(CI)F"]
    if owner_sid and owner_sid not in (SID_SYSTEM, SID_ADMINS):
        grants.append(f"*{owner_sid}:(OI)(CI)RX")
    icacls = _sysexe("icacls.exe")
    subprocess.run([icacls, path, "/setowner", f"*{SID_ADMINS}", "/T", "/C", "/Q"],
                   capture_output=True, creationflags=CREATE_NO_WINDOW, check=False)
    r = subprocess.run([icacls, path, "/inheritance:r", "/grant:r", *grants, "/Q"],
                       capture_output=True, creationflags=CREATE_NO_WINDOW, check=False)
    if r.returncode != 0:
        raise OSError(f"icacls failed for {path}: rc={r.returncode}")


def run_scheduled_task(name: str) -> bool:
    if not IS_WIN:
        return False
    schtasks = _sysexe("schtasks.exe")
    r = subprocess.run([schtasks, "/Run", "/TN", name], capture_output=True,
                       creationflags=CREATE_NO_WINDOW, check=False)
    return r.returncode == 0


def end_scheduled_task(name: str) -> None:
    if not IS_WIN:
        return
    subprocess.run([_sysexe("schtasks.exe"), "/End", "/TN", name], capture_output=True,
                   creationflags=CREATE_NO_WINDOW, check=False)


# ---------------------------------------------------------------- single-instance lock
LOCK_OFFSET = 4096


class InstanceLock:
    """Exclusive lock on a byte far from the start; PID is written at offset 0 (readable)."""

    def __init__(self, path: str):
        self.path = path
        self.fd = None

    def acquire(self) -> bool:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0))
        try:
            os.lseek(fd, LOCK_OFFSET, 0)
            if IS_WIN:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, LOCK_OFFSET)
        except OSError:
            os.close(fd)
            return False
        os.lseek(fd, 0, 0)
        os.write(fd, f"{os.getpid():<32}".encode())
        self.fd = fd
        return True

    def release(self) -> None:
        if self.fd is None:
            return
        try:
            os.lseek(self.fd, LOCK_OFFSET, 0)
            if IS_WIN:
                msvcrt.locking(self.fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        os.close(self.fd)
        self.fd = None


def lock_is_held(path: str) -> bool:
    if not os.path.exists(path):
        return False
    lk = InstanceLock(path)
    if lk.acquire():
        lk.release()
        return False
    return True


def lock_pid(path: str) -> int | None:
    try:
        with open(path, "rb", buffering=0) as f:   # unbuffered: must not touch the locked byte
            raw = f.read(32)
        return int(raw.decode("ascii", "ignore").strip() or 0) or None
    except (OSError, ValueError):
        return None
