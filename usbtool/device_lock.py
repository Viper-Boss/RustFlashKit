# SPDX-License-Identifier: GPL-3.0-only
"""跨进程独占 EDL，防止两个工具窗口同时连接。进程退出后由系统释放。"""
import contextlib
import os
import tempfile


@contextlib.contextmanager
def exclusive():
    message = '另一个检测或刷机任务正在使用设备，请等它结束后再操作'
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        api = ctypes.WinDLL('kernel32', use_last_error=True)
        api.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
        api.CreateMutexW.restype = wintypes.HANDLE
        api.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        api.WaitForSingleObject.restype = wintypes.DWORD
        api.ReleaseMutex.argtypes = (wintypes.HANDLE,)
        api.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = api.CreateMutexW(None, False, r'Local\RustSimHub-UsbTool-EDL')
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        acquired = False
        try:
            status = api.WaitForSingleObject(handle, 0)
            if status not in (0, 0x80):
                if status == 0x102:
                    raise RuntimeError(message)
                raise ctypes.WinError(ctypes.get_last_error())
            acquired = True
            yield
        finally:
            if acquired:
                api.ReleaseMutex(handle)
            api.CloseHandle(handle)
    else:
        import fcntl
        with open(os.path.join(tempfile.gettempdir(), f'rustsimhub-edl-{os.getuid()}.lock'), 'a') as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError(message) from None
            try:
                yield
            finally:
                fcntl.flock(stream, fcntl.LOCK_UN)
