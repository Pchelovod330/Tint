"""
Глобальные горячие клавиши Windows без сторонних библиотек.
Слушатель живёт в своём потоке и кладёт нажатия в очередь (queue),
а окно приложения забирает их из главного потока.
"""
import ctypes
import queue
import threading
from ctypes import wintypes

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
VK_LEFT, VK_RIGHT = 0x25, 0x27
WM_HOTKEY, WM_QUIT = 0x0312, 0x0012

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
user32.RegisterHotKey.restype = wintypes.BOOL
user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
user32.UnregisterHotKey.restype = wintypes.BOOL
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = ctypes.c_int
user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostThreadMessageW.restype = wintypes.BOOL
kernel32.GetCurrentThreadId.restype = wintypes.DWORD


class HotkeyListener:
    """bindings: {id: (модификаторы, код клавиши, название для сообщений)}"""

    def __init__(self, bindings):
        self.bindings = bindings
        self.queue = queue.Queue()  # сюда попадают id сработавших клавиш
        self.failed = []            # названия клавиш, которые не удалось занять
        self._thread_id = None
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        self._thread_id = kernel32.GetCurrentThreadId()
        registered = []
        for hid, (mods, vk, title) in self.bindings.items():
            if user32.RegisterHotKey(None, hid, mods | MOD_NOREPEAT, vk):
                registered.append(hid)
            else:
                self.failed.append(title)  # обычно сочетание уже занято другой программой
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY:
                self.queue.put(int(msg.wParam))
        for hid in registered:
            user32.UnregisterHotKey(None, hid)

    def stop(self):
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
