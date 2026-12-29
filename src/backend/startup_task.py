"""Reads or switches the startup task of the Store package (MSIX, `windows.startupTask`).

Windows only shows the task to processes with the package identity. The app's own child processes
keep it only if their executable lies inside the package, so Windows PowerShell started by the app
cannot see the task, but this backend executable can. WinRT is called through ctypes (combase),
no extra dependency.

Usage: `nicknotes-backend.exe --startup-task state|enable|disable`. The result is the exit code
`EXIT_STATE_BASE + StartupTaskState` (Disabled 0, DisabledByUser 1, Enabled 2, DisabledByPolicy 3,
EnabledByPolicy 4), because the windowed build has no reliable stdout. Failures exit with
`EXIT_FAILURE` and a message on stderr if one is attached.
"""
from __future__ import annotations

import ctypes
import sys
import time
import uuid
from ctypes import wintypes

TASK_ID = 'NickNotesService'
EXIT_STATE_BASE = 10
EXIT_FAILURE = 2
ACTIONS = ('state', 'enable', 'disable')

_STATICS_IID = 'ee5b60bd-a148-41a7-b26e-e8b88a1e62f8'  # IStartupTaskStatics
_ASYNC_INFO_IID = '00000036-0000-0000-c000-000000000046'  # IAsyncInfo
_ASYNC_STARTED, _ASYNC_COMPLETED = 0, 1


class _Guid(ctypes.Structure):
    _fields_ = [('data1', wintypes.DWORD), ('data2', wintypes.WORD), ('data3', wintypes.WORD), ('data4', ctypes.c_ubyte * 8)]

    @classmethod
    def parse(cls, text: str) -> '_Guid':
        value = uuid.UUID(text)
        return cls(value.time_low, value.time_mid, value.time_hi_version, (ctypes.c_ubyte * 8)(*value.bytes[8:]))


def _call(obj: ctypes.c_void_p, index: int, *args, argtypes=()) -> None:
    """Calls vtable slot `index` of a COM/WinRT interface; a failing HRESULT raises OSError."""
    slot = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0][index]
    ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *argtypes)(slot)(obj, *args)


def _release(obj: ctypes.c_void_p) -> None:
    if obj:
        slot = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0][2]
        ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(slot)(obj)


class _WinRT:
    def __init__(self) -> None:
        self.combase = ctypes.WinDLL('combase')
        for name, argtypes in {
            'RoInitialize': [ctypes.c_int],
            'WindowsCreateString': [wintypes.LPCWSTR, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)],
            'RoGetActivationFactory': [ctypes.c_void_p, ctypes.POINTER(_Guid), ctypes.POINTER(ctypes.c_void_p)],
        }.items():
            function = getattr(self.combase, name)
            function.argtypes, function.restype = argtypes, ctypes.HRESULT
        self.combase.WindowsDeleteString.argtypes = [ctypes.c_void_p]
        self.combase.RoInitialize(1)  # multithreaded apartment; async operations complete on the thread pool

    def string(self, text: str) -> ctypes.c_void_p:
        handle = ctypes.c_void_p()
        self.combase.WindowsCreateString(text, len(text), ctypes.byref(handle))
        return handle

    def factory(self, class_name: str, iid: str) -> ctypes.c_void_p:
        name, factory = self.string(class_name), ctypes.c_void_p()
        try:
            self.combase.RoGetActivationFactory(name, ctypes.byref(_Guid.parse(iid)), ctypes.byref(factory))
        finally:
            self.combase.WindowsDeleteString(name)
        return factory


def _await(operation: ctypes.c_void_p, result_type, timeout: float = 15.0):
    """Waits for an IAsyncOperation<T> and returns GetResults() as `result_type`."""
    info, status = ctypes.c_void_p(), ctypes.c_int()
    _call(operation, 0, ctypes.byref(_Guid.parse(_ASYNC_INFO_IID)), ctypes.byref(info),
          argtypes=(ctypes.POINTER(_Guid), ctypes.POINTER(ctypes.c_void_p)))
    try:
        deadline = time.monotonic() + timeout
        while True:
            _call(info, 7, ctypes.byref(status), argtypes=(ctypes.POINTER(ctypes.c_int),))  # IAsyncInfo.Status
            if status.value != _ASYNC_STARTED:
                break
            if time.monotonic() > deadline:
                raise TimeoutError('Windows hat nicht rechtzeitig geantwortet.')
            time.sleep(0.02)
        if status.value != _ASYNC_COMPLETED:
            code = ctypes.c_long()
            _call(info, 8, ctypes.byref(code), argtypes=(ctypes.POINTER(ctypes.c_long),))  # IAsyncInfo.ErrorCode
            raise OSError(f'Windows meldet 0x{code.value & 0xFFFFFFFF:08X}.')
        result = result_type()
        _call(operation, 8, ctypes.byref(result), argtypes=(ctypes.POINTER(result_type),))  # GetResults
        return result
    finally:
        _release(info)


def run(action: str, task_id: str = TASK_ID) -> int:
    """Performs `action` on the startup task and returns its StartupTaskState afterwards."""
    winrt = _WinRT()
    statics = winrt.factory('Windows.ApplicationModel.StartupTask', _STATICS_IID)
    task_name, operation, task, state = winrt.string(task_id), ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_int()
    try:
        _call(statics, 7, task_name, ctypes.byref(operation), argtypes=(ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)))  # GetAsync
        task = _await(operation, ctypes.c_void_p)
        if action == 'enable':
            request = ctypes.c_void_p()
            _call(task, 6, ctypes.byref(request), argtypes=(ctypes.POINTER(ctypes.c_void_p),))  # RequestEnableAsync
            try:
                return _await(request, ctypes.c_int).value
            finally:
                _release(request)
        if action == 'disable':
            _call(task, 7)  # Disable
        _call(task, 8, ctypes.byref(state), argtypes=(ctypes.POINTER(ctypes.c_int),))  # State
        return state.value
    finally:
        winrt.combase.WindowsDeleteString(task_name)
        for obj in (task, operation, statics):
            _release(obj)


def main(argv: list[str]) -> int:
    index = argv.index('--startup-task')
    action = argv[index + 1] if index + 1 < len(argv) else ''
    try:
        if action not in ACTIONS:
            raise ValueError(f'Unbekannte Autostart-Aktion: {action or "(leer)"}')
        return EXIT_STATE_BASE + run(action)
    except Exception as error:  # noqa: BLE001 - the exit code is the only channel back to the app
        if sys.stderr is not None:
            print(error, file=sys.stderr)
        return EXIT_FAILURE
