import os
import ctypes
from typing import Optional

_DIR = os.path.dirname(os.path.abspath(__file__))
_DYLIB_PATH = os.path.join(_DIR, "native_bridge.dylib")

_native = None
if os.path.exists(_DYLIB_PATH):
    try:
        _native = ctypes.CDLL(_DYLIB_PATH)
        
        _native.native_open_app.argtypes = [ctypes.c_char_p]
        _native.native_open_app.restype = ctypes.c_int
        
        _native.native_is_app_running.argtypes = [ctypes.c_char_p]
        _native.native_is_app_running.restype = ctypes.c_int
        
        _native.native_open_url.argtypes = [ctypes.c_char_p]
        _native.native_open_url.restype = ctypes.c_int
        
    except Exception as e:
        print(f"[NativeBridge] Error loading dylib: {e}")
        _native = None

def open_app(app_name: str) -> bool:
    """Launches an application using native macOS APIs. Very fast."""
    if not _native:
        return False
    return _native.native_open_app(app_name.encode('utf-8')) == 1

def is_app_running(app_name: str) -> bool:
    """Checks if an app is running natively."""
    if not _native:
        return False
    return _native.native_is_app_running(app_name.encode('utf-8')) == 1

def open_url(url: str) -> bool:
    """Opens a URL using the default browser natively."""
    if not _native:
        return False
    return _native.native_open_url(url.encode('utf-8')) == 1
