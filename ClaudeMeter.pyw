# /// script
# requires-python = ">=3.8"
# dependencies = []
# ///
# Claude Meter - Claude の利用制限の使用状況を常時表示する小さなウィンドウ（Python 版）
# 標準ライブラリの ctypes だけで動く（tkinter は使わない）。ウィンドウ・メニュー・設定画面は Win32 API と GDI+ で
# 直接作っているので、tkinter が同梱されない・読み込めない Python（uv が管理する Python など）でも動く。
# `uv run ClaudeMeter.pyw` でも、python.org の Python で `ClaudeMeter.pyw` をダブルクリックしても起動できる。
import ctypes
import ctypes.wintypes as wt
import datetime as dt
import json
import math
import os
import queue
import re
import shutil
import struct
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import winreg
import zlib

APP_DIR = os.path.dirname(os.path.abspath(__file__))
ICON_PATH = os.path.join(APP_DIR, "src", "app.ico")
UTC = dt.timezone.utc

# ---------- Win32 API ----------
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
try:
    shcore = ctypes.WinDLL("shcore")
except OSError:
    shcore = None

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class RECT(ctypes.Structure):
    _fields_ = [("left", wt.LONG), ("top", wt.LONG), ("right", wt.LONG), ("bottom", wt.LONG)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", RECT), ("rcWork", RECT), ("dwFlags", wt.DWORD)]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR)]


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD), ("Data4", ctypes.c_ubyte * 8)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT), ("uFlags", wt.UINT),
                ("uCallbackMessage", wt.UINT), ("hIcon", wt.HICON), ("szTip", wt.WCHAR * 128),
                ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD), ("szInfo", wt.WCHAR * 256),
                ("uVersion", wt.UINT), ("szInfoTitle", wt.WCHAR * 64), ("dwInfoFlags", wt.DWORD),
                ("guidItem", GUID), ("hBalloonIcon", wt.HICON)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                ("biBitCount", wt.WORD), ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


def _proto(fn, restype, *argtypes):
    fn.restype = restype
    fn.argtypes = argtypes


_proto(user32.MonitorFromPoint, ctypes.c_void_p, wt.POINT, wt.DWORD)
_proto(user32.GetMonitorInfoW, wt.BOOL, ctypes.c_void_p, ctypes.POINTER(MONITORINFO))
_proto(user32.GetWindowRect, wt.BOOL, wt.HWND, ctypes.POINTER(RECT))
_proto(user32.RegisterClassW, wt.ATOM, ctypes.POINTER(WNDCLASSW))
_proto(user32.CreateWindowExW, wt.HWND, wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
       ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID)
_proto(user32.DefWindowProcW, LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
_proto(user32.GetMessageW, wt.BOOL, ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT)
_proto(user32.TranslateMessage, wt.BOOL, ctypes.POINTER(wt.MSG))
_proto(user32.DispatchMessageW, LRESULT, ctypes.POINTER(wt.MSG))
_proto(user32.RegisterWindowMessageW, wt.UINT, wt.LPCWSTR)
_proto(user32.CreatePopupMenu, wt.HMENU)
_proto(user32.AppendMenuW, wt.BOOL, wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR)
_proto(user32.TrackPopupMenu, ctypes.c_int, wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND,
       ctypes.c_void_p)
_proto(user32.DestroyMenu, wt.BOOL, wt.HMENU)
_proto(user32.GetCursorPos, wt.BOOL, ctypes.POINTER(wt.POINT))
_proto(user32.SetForegroundWindow, wt.BOOL, wt.HWND)
_proto(user32.PostMessageW, wt.BOOL, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
_proto(user32.LoadImageW, wt.HANDLE, wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT)
_proto(user32.LoadIconW, wt.HICON, wt.HINSTANCE, ctypes.c_void_p)
_proto(user32.GetSystemMetrics, ctypes.c_int, ctypes.c_int)
_proto(user32.GetDC, wt.HDC, wt.HWND)
_proto(user32.ReleaseDC, ctypes.c_int, wt.HWND, wt.HDC)
_proto(shell32.Shell_NotifyIconW, wt.BOOL, wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW))
_proto(kernel32.CreateMutexW, wt.HANDLE, wt.LPVOID, wt.BOOL, wt.LPCWSTR)
_proto(kernel32.GetModuleHandleW, wt.HMODULE, wt.LPCWSTR)
_proto(gdi32.CreateCompatibleDC, wt.HDC, wt.HDC)
_proto(gdi32.CreateCompatibleBitmap, wt.HBITMAP, wt.HDC, ctypes.c_int, ctypes.c_int)
_proto(gdi32.SelectObject, wt.HGDIOBJ, wt.HDC, wt.HGDIOBJ)
_proto(gdi32.BitBlt, wt.BOOL, wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HDC, ctypes.c_int,
       ctypes.c_int, wt.DWORD)
_proto(gdi32.GetDIBits, ctypes.c_int, wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT, ctypes.c_void_p, ctypes.c_void_p, wt.UINT)
_proto(gdi32.DeleteObject, wt.BOOL, wt.HGDIOBJ)
_proto(gdi32.DeleteDC, wt.BOOL, wt.HDC)
_proto(advapi32.RegLoadMUIStringW, wt.LONG, ctypes.c_void_p, wt.LPCWSTR, wt.LPWSTR, wt.DWORD, ctypes.c_void_p,
       wt.DWORD, wt.LPCWSTR)
_proto(user32.SetTimer, ctypes.c_size_t, wt.HWND, ctypes.c_size_t, wt.UINT, ctypes.c_void_p)
_proto(user32.KillTimer, wt.BOOL, wt.HWND, ctypes.c_size_t)
_proto(user32.ShowWindow, wt.BOOL, wt.HWND, ctypes.c_int)
_proto(user32.SetWindowPos, wt.BOOL, wt.HWND, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int,
       ctypes.c_int, wt.UINT)
_proto(user32.InvalidateRect, wt.BOOL, wt.HWND, ctypes.c_void_p, wt.BOOL)
_proto(user32.UpdateWindow, wt.BOOL, wt.HWND)
_proto(user32.BeginPaint, wt.HDC, wt.HWND, ctypes.c_void_p)
_proto(user32.EndPaint, wt.BOOL, wt.HWND, ctypes.c_void_p)
_proto(user32.SetLayeredWindowAttributes, wt.BOOL, wt.HWND, wt.COLORREF, ctypes.c_ubyte, wt.DWORD)
_proto(user32.PostQuitMessage, None, ctypes.c_int)
_proto(user32.DestroyWindow, wt.BOOL, wt.HWND)
_proto(user32.IsWindowVisible, wt.BOOL, wt.HWND)
_proto(user32.LoadCursorW, wt.HANDLE, wt.HINSTANCE, ctypes.c_void_p)
_proto(user32.AdjustWindowRectEx, wt.BOOL, ctypes.POINTER(RECT), wt.DWORD, wt.BOOL, wt.DWORD)
_proto(user32.SendMessageW, ctypes.c_ssize_t, wt.HWND, wt.UINT, ctypes.c_size_t, ctypes.c_void_p)
_proto(user32.SetWindowTextW, wt.BOOL, wt.HWND, wt.LPCWSTR)
_proto(user32.GetWindowTextW, ctypes.c_int, wt.HWND, wt.LPWSTR, ctypes.c_int)
_proto(user32.GetWindowTextLengthW, ctypes.c_int, wt.HWND)
_proto(user32.EnableWindow, wt.BOOL, wt.HWND, wt.BOOL)
_proto(user32.IsDialogMessageW, wt.BOOL, wt.HWND, ctypes.POINTER(wt.MSG))
_proto(user32.PeekMessageW, wt.BOOL, ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT)
_proto(user32.MessageBoxW, ctypes.c_int, wt.HWND, wt.LPCWSTR, wt.LPCWSTR, wt.UINT)
_proto(user32.GetSysColorBrush, ctypes.c_void_p, ctypes.c_int)
_proto(user32.SetFocus, wt.HWND, wt.HWND)
_proto(gdi32.CreateFontW, wt.HANDLE, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.DWORD,
       wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.LPCWSTR)
_proto(gdi32.SetTextColor, wt.COLORREF, wt.HDC, wt.COLORREF)
_proto(gdi32.SetBkMode, ctypes.c_int, wt.HDC, ctypes.c_int)
_proto(gdi32.SetTextAlign, wt.UINT, wt.HDC, wt.UINT)
_proto(gdi32.TextOutW, wt.BOOL, wt.HDC, ctypes.c_int, ctypes.c_int, wt.LPCWSTR, ctypes.c_int)
_proto(gdi32.GetTextExtentPoint32W, wt.BOOL, wt.HDC, wt.LPCWSTR, ctypes.c_int, ctypes.POINTER(wt.SIZE))
_proto(kernel32.CreateActCtxW, ctypes.c_void_p, ctypes.c_void_p)
_proto(kernel32.ActivateActCtx, wt.BOOL, ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t))
if shcore is not None:
    _proto(shcore.GetDpiForMonitor, ctypes.c_long, ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(wt.UINT),
           ctypes.POINTER(wt.UINT))


# ---------- 設定 ----------
def to_bool(v):
    if isinstance(v, str):
        return v.strip().lower() == "true"
    return bool(v)


class Settings:
    DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "ClaudeMeter")
    FILE = os.path.join(DIR, "settings.json")

    def __init__(self):
        self.refresh_minutes = 5
        self.peak_time_zone = "Pacific Standard Time"
        self.peak_start = "05:00"
        self.peak_end = "11:00"
        self.peak_weekdays_only = True
        self.top_most = True
        self.opacity = 0.95
        self.style = "bar"  # "bar" または "gauge"（スピードメーター）
        self.gauge_vertical = False  # スピードメーターを縦に並べる
        self.show_fable = True  # Fable を使えないプランでは非表示にできる
        self.gauge_sweep = True  # スピードメーター表示で起動時に針をスイープさせる
        self.show_credits = True  # 追加クレジット（月間の使用額）。無効なアカウントでは自動で隠れる
        self.x = -1
        self.y = -1

    # exe 版と同じファイル・同じキーを使うので設定はそのまま引き継がれる
    @classmethod
    def load(cls):
        s = cls()
        try:
            if os.path.exists(cls.FILE):
                with open(cls.FILE, encoding="utf-8-sig") as f:
                    d = json.load(f)
                if "refreshMinutes" in d: s.refresh_minutes = max(1, int(d["refreshMinutes"]))
                if "peakTimeZone" in d: s.peak_time_zone = str(d["peakTimeZone"])
                if "peakStart" in d: s.peak_start = str(d["peakStart"])
                if "peakEnd" in d: s.peak_end = str(d["peakEnd"])
                if "peakWeekdaysOnly" in d: s.peak_weekdays_only = to_bool(d["peakWeekdaysOnly"])
                if "topMost" in d: s.top_most = to_bool(d["topMost"])
                if "style" in d: s.style = "gauge" if str(d["style"]) == "gauge" else "bar"
                if "gaugeVertical" in d: s.gauge_vertical = to_bool(d["gaugeVertical"])
                if "showFable" in d: s.show_fable = to_bool(d["showFable"])
                if "gaugeSweep" in d: s.gauge_sweep = to_bool(d["gaugeSweep"])
                if "showCredits" in d: s.show_credits = to_bool(d["showCredits"])
                if "opacity" in d: s.opacity = min(1.0, max(0.3, float(d["opacity"])))
                if "x" in d: s.x = int(d["x"])
                if "y" in d: s.y = int(d["y"])
        except Exception:
            pass
        s.save()
        return s

    def save(self):
        try:
            os.makedirs(self.DIR, exist_ok=True)
            d = {
                "refreshMinutes": self.refresh_minutes,
                "peakTimeZone": self.peak_time_zone,
                "peakStart": self.peak_start,
                "peakEnd": self.peak_end,
                "peakWeekdaysOnly": self.peak_weekdays_only,
                "style": self.style,
                "gaugeVertical": self.gauge_vertical,
                "showFable": self.show_fable,
                "gaugeSweep": self.gauge_sweep,
                "showCredits": self.show_credits,
                "topMost": self.top_most,
                "opacity": self.opacity,
                "x": self.x,
                "y": self.y,
            }
            # 手編集しやすいよう1項目1行にする
            with open(self.FILE, "w", encoding="utf-8", newline="\r\n") as f:
                f.write(json.dumps(d, indent=2, ensure_ascii=False))
        except Exception:
            pass


# ---------- 使用状況の取得 ----------
class UsageWindow:
    def __init__(self):
        self.present = False
        self.utilization = 0.0  # 0-100
        self.resets_at = None  # ローカル時刻（naive）
        self.detail = None  # リセット時刻の代わりに出す文字の行（追加クレジットの金額など）


class UsageResult:
    def __init__(self):
        self.five_hour = UsageWindow()
        self.weekly = UsageWindow()
        self.weekly_fable = UsageWindow()
        self.credits = UsageWindow()  # 追加クレジット。有効なときだけ present
        self.error = None
        self.raw_body = None
        self.fetched_at = dt.datetime.now()
        self.source = None  # 璃奈ちゃんボードから受け取ったときはその名前


class UsageClient:
    ENDPOINT = "https://api.anthropic.com/api/oauth/usage"
    TOKEN_URL = "https://platform.claude.com/v1/oauth/token"
    CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"  # Claude Code の公開クライアントID
    USER_AGENT = "ClaudeMeter/1.0"
    _cred_lock = threading.Lock()

    @staticmethod
    def credentials_path():
        d = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
        return os.path.join(d, ".credentials.json")

    @classmethod
    def _read_credentials(cls):
        """(全体, claudeAiOauth, エラー) を返す"""
        path = cls.credentials_path()
        if not os.path.exists(path):
            return None, None, "Claude Code のログイン情報が見つかりません（claude で /login してください）"
        try:
            with open(path, encoding="utf-8-sig") as f:
                d = json.load(f)
            oauth = d.get("claudeAiOauth")
            if not isinstance(oauth, dict) or "accessToken" not in oauth:
                return None, None, "ログイン情報にアクセストークンがありません（claude で /login してください）"
            return d, oauth, None
        except Exception as ex:
            return None, None, "ログイン情報を読めません: " + str(ex)

    # 毎回ファイルを読み直し、期限切れ（または force）ならリフレッシュして書き戻す。
    # 書き戻すことで Claude Code CLI 側も新しいトークンをそのまま使える。
    @classmethod
    def _get_access_token(cls, force):
        """(トークン, エラー) を返す"""
        with cls._cred_lock:
            all_, oauth, err = cls._read_credentials()
            if all_ is None:
                return None, err

            expires_at = int(oauth.get("expiresAt") or 0)
            now_ms = int(time.time() * 1000)
            if not force and expires_at > now_ms + 60000:
                return str(oauth["accessToken"]), None

            rt = oauth.get("refreshToken")
            if not rt:
                return None, "トークンの期限切れ（claude で /login してください）"
            try:
                body = {"grant_type": "refresh_token", "refresh_token": str(rt), "client_id": cls.CLIENT_ID}
                scopes = oauth.get("scopes")
                if isinstance(scopes, list) and scopes:
                    body["scope"] = " ".join(str(s) for s in scopes)
                res = json.loads(cls._request(cls.TOKEN_URL, data=json.dumps(body).encode("utf-8"),
                                              headers={"Content-Type": "application/json"}, timeout=30))
                at = res.get("access_token")
                if not at:
                    return None, "トークン更新に失敗（claude で /login してください）"
                oauth["accessToken"] = str(at)
                if res.get("refresh_token"):
                    oauth["refreshToken"] = str(res["refresh_token"])
                if res.get("expires_in") is not None:
                    oauth["expiresAt"] = now_ms + int(res["expires_in"]) * 1000
                if res.get("refresh_token_expires_in") is not None:
                    oauth["refreshTokenExpiresAt"] = now_ms + int(res["refresh_token_expires_in"]) * 1000
                cls._write_credentials(all_)
                return str(at), None
            except urllib.error.HTTPError as ex:
                if ex.code in (400, 401):
                    return None, "ログインの有効期限切れ（claude で /login してください）"
                return None, "トークン更新の通信エラー: " + str(ex)
            except urllib.error.URLError as ex:
                return None, "トークン更新の通信エラー: " + str(ex.reason)
            except Exception as ex:
                return None, "トークン更新に失敗: " + str(ex)

    @classmethod
    def _write_credentials(cls, all_):
        path = cls.credentials_path()
        tmp = path + ".claudemeter.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(json.dumps(all_, ensure_ascii=False, separators=(",", ":")))
            shutil.copyfile(tmp, path)
        finally:
            # トークンを含む一時ファイルを失敗時にも残さない
            try:
                os.remove(tmp)
            except OSError:
                pass

    @classmethod
    def _request(cls, url, data=None, headers=None, timeout=15):
        h = {"Accept": "application/json", "User-Agent": cls.USER_AGENT}
        h.update(headers or {})
        req = urllib.request.Request(url, data=data, headers=h, method="POST" if data is not None else "GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8")

    @classmethod
    def _get_usage(cls, token):
        return cls._request(cls.ENDPOINT, headers={"Authorization": "Bearer " + token,
                                                   "anthropic-beta": "oauth-2025-04-20"})

    # 璃奈ちゃんボード（同じ PC で動く利用状況ダッシュボード）が起動していれば、そこが取得した応答を受け取る。
    # 両方がそれぞれ取得すると取得回数の上限（HTTP 429）に達しやすいため。起動していなければ自分で取得する。
    RINA_URL = "http://127.0.0.1:8765/api/limits/shared"

    @classmethod
    def _from_rina(cls):
        """璃奈ちゃんボードから受け取った UsageResult。起動していない・応答がおかしいときは None"""
        try:
            req = urllib.request.Request(cls.RINA_URL, headers={"Accept": "application/json",
                                                                "User-Agent": cls.USER_AGENT})
            # 127.0.0.1 宛てなのでプロキシを通さない
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=20) as resp:
                d = json.loads(resp.read().decode("utf-8"))
        except Exception:
            return None
        if not isinstance(d, dict) or d.get("app") != "rina-chan-board":
            return None
        r = UsageResult()
        r.source = "璃奈ちゃんボード"
        raw = d.get("raw")
        if isinstance(raw, dict):
            try:
                r.raw_body = json.dumps(raw, ensure_ascii=False)
                cls._parse(r.raw_body, r)
            except Exception as ex:
                r.error = "取得失敗: " + str(ex)
                return r
            if d.get("fetchedAt"):
                r.fetched_at = dt.datetime.fromtimestamp(float(d["fetchedAt"]))
        if d.get("error"):
            r.error = str(d["error"])
        elif not isinstance(raw, dict):
            return None
        return r

    @classmethod
    def fetch(cls):
        r = cls._from_rina()
        if r is not None:
            return r
        r = UsageResult()
        token, err = cls._get_access_token(False)
        if token is None:
            r.error = err
            return r
        try:
            try:
                body = cls._get_usage(token)
            except urllib.error.HTTPError as ex:
                # 期限内でも失効していることがあるので1回だけ更新して再試行
                if ex.code != 401:
                    raise
                token, err = cls._get_access_token(True)
                if token is None:
                    r.error = err
                    return r
                body = cls._get_usage(token)
            r.raw_body = body
            cls._parse(body, r)
        except urllib.error.HTTPError as ex:
            if ex.code == 401:
                r.error = "認証エラー（claude で /login してください）"
            elif ex.code == 429:
                r.error = "取得回数の制限中（しばらく待ってください）"
            else:
                r.error = "取得失敗: HTTP %d" % ex.code
        except urllib.error.URLError as ex:
            r.error = "通信エラー: " + str(ex.reason)
        except Exception as ex:
            r.error = "取得失敗: " + str(ex)
        return r

    @classmethod
    def _parse(cls, body, r):
        d = json.loads(body)
        r.five_hour = cls._to_window(d, "five_hour")
        r.weekly = cls._to_window(d, "seven_day")
        r.credits = cls._to_credits(d)

        # モデル別の週間枠は limits[] に { scope: { model: { display_name } }, percent, resets_at } で入っている
        limits = d.get("limits")
        if isinstance(limits, list):
            for o in limits:
                if not isinstance(o, dict):
                    continue
                name = dig(o, "scope", "model", "display_name")
                if name is None or "fable" not in str(name).lower():
                    continue
                w = UsageWindow()
                if o.get("percent") is not None:
                    w.present = True
                    w.utilization = float(o["percent"])
                if "resets_at" in o:
                    w.resets_at = to_local_time(o["resets_at"])
                if w.present:
                    r.weekly_fable = w
                    return
        # 念のため seven_day_fable のようなキーでも探す
        for key in d:
            if "fable" in key.lower():
                w = cls._to_window(d, key)
                if w.present:
                    r.weekly_fable = w
                    return

    # 追加クレジットは spend に { enabled, used/limit: { amount_minor, exponent, currency } } で入っている。
    # 無いときは extra_usage { is_enabled, used_credits, monthly_limit, decimal_places, currency } を使う
    @staticmethod
    def _to_credits(d):
        w = UsageWindow()
        sp = d.get("spend")
        ex = d.get("extra_usage")
        if isinstance(sp, dict) and sp.get("enabled") and isinstance(sp.get("used"), dict):
            def money(o):
                if not isinstance(o, dict) or o.get("amount_minor") is None:
                    return None
                return float(o["amount_minor"]) / 10 ** int(o.get("exponent") or 0)
            used, limit = money(sp["used"]), money(sp.get("limit"))
            currency = sp["used"].get("currency") or "USD"
            pct = sp.get("percent")
        elif isinstance(ex, dict) and ex.get("is_enabled") and ex.get("used_credits") is not None:
            k = 10 ** int(ex.get("decimal_places") or 0)
            used = float(ex["used_credits"]) / k
            limit = float(ex["monthly_limit"]) / k if ex.get("monthly_limit") is not None else None
            currency = ex.get("currency") or "USD"
            pct = ex.get("utilization")
        else:
            return w
        if used is None:
            return w
        w.present = True
        if limit:
            w.utilization = used / limit * 100
        elif pct is not None:
            w.utilization = float(pct)
        w.detail = ["使用 " + format_money(used, currency)]
        if limit is not None:
            w.detail.append("上限 " + format_money(limit, currency))
        return w

    @staticmethod
    def _to_window(d, key):
        w = UsageWindow()
        o = d.get(key)
        if not isinstance(o, dict):
            return w
        if o.get("utilization") is not None:
            w.present = True
            w.utilization = float(o["utilization"])
        if "resets_at" in o:
            w.resets_at = to_local_time(o["resets_at"])
        return w


def format_money(v, currency):
    sym = {"USD": "$", "EUR": "€", "GBP": "£", "JPY": "¥"}.get(currency)
    digits = 0 if currency == "JPY" else 2
    return (sym + "{:,.{}f}".format(v, digits)) if sym else "{:,.2f} {}".format(v, currency)


def dig(o, *keys):
    for k in keys:
        if not isinstance(o, dict) or o.get(k) is None:
            return None
        o = o[k]
    return o


# resets_at は ISO 文字列か UNIX 秒
def to_local_time(v):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return dt.datetime.fromtimestamp(v)
    try:
        s = str(v).strip()
        if s.endswith(("Z", "z")):
            s = s[:-1] + "+00:00"
        # 古い Python の fromisoformat は小数秒が3桁か6桁でないと読めない
        s = re.sub(r"\.(\d+)", lambda m: "." + m.group(1)[:6].ljust(6, "0"), s)
        t = dt.datetime.fromisoformat(s)
        return t if t.tzinfo is None else t.astimezone().replace(tzinfo=None)
    except ValueError:
        return None


def utc_to_machine(u):
    """naive UTC → この PC のローカル時刻（naive）"""
    return u.replace(tzinfo=UTC).astimezone().replace(tzinfo=None)


def utc_now():
    return dt.datetime.now(UTC).replace(tzinfo=None)


# ---------- タイムゾーン ----------
# exe 版の設定と互換にするため、Windows のタイムゾーン ID（"Pacific Standard Time" など）を
# レジストリの定義からそのまま使う（zoneinfo は Windows では tzdata の追加が要るため使わない）。
TZ_KEY = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Time Zones"


def _mui_string(key, name):
    try:
        buf = ctypes.create_unicode_buffer(512)
        if advapi32.RegLoadMUIStringW(key.handle, name, buf, ctypes.sizeof(buf), None, 0, None) == 0:
            return buf.value
    except Exception:
        pass
    return None


def _parse_tzi(b):
    bias, std_bias, dlt_bias = struct.unpack_from("<3l", b, 0)
    return bias, std_bias, dlt_bias, struct.unpack_from("<8H", b, 12), struct.unpack_from("<8H", b, 28)


class WinZone:
    def __init__(self, zid):
        self.id = zid
        self._dynamic = {}
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, TZ_KEY + "\\" + zid) as k:
            self.display = _mui_string(k, "MUI_Display") or winreg.QueryValueEx(k, "Display")[0]
            self._tzi = _parse_tzi(winreg.QueryValueEx(k, "TZI")[0])
            try:
                with winreg.OpenKey(k, "Dynamic DST") as d:
                    first = winreg.QueryValueEx(d, "FirstEntry")[0]
                    last = winreg.QueryValueEx(d, "LastEntry")[0]
                    for y in range(first, last + 1):
                        try:
                            self._dynamic[y] = _parse_tzi(winreg.QueryValueEx(d, str(y))[0])
                        except OSError:
                            pass
            except OSError:
                pass
        if self._dynamic:
            self._first, self._last = min(self._dynamic), max(self._dynamic)
        self._years = {}

    @property
    def base_bias(self):
        return self._rule(dt.date.today().year)[0]

    def _rule(self, year):
        # 年ごとの定義（Dynamic DST）があれば使い、範囲外の年は端の年の定義を使う
        if not self._dynamic:
            return self._tzi
        return self._dynamic.get(min(max(year, self._first), self._last), self._tzi)

    @staticmethod
    def _transition(year, st):
        w_year, month, dow, day, hour, minute, sec, ms = st
        if w_year != 0:
            base = dt.datetime(year, month, day)
        else:
            # day 番目（5 は最終）の dow 曜日（0 = 日曜）
            first = dt.date(year, month, 1)
            d = 1 + (dow - (first.weekday() + 1) % 7) % 7 + (day - 1) * 7
            nxt = dt.date(year + (month == 12), month % 12 + 1, 1)
            while d > (nxt - first).days:
                d -= 7
            base = dt.datetime(year, month, d)
        return base + dt.timedelta(hours=hour, minutes=minute, seconds=sec, milliseconds=ms)

    def _year(self, year):
        """(bias, std_bias, dlt_bias, 夏時間開始 UTC, 夏時間終了 UTC)。夏時間なしなら開始・終了は None"""
        c = self._years.get(year)
        if c is None:
            bias, sb, db, std, dlt = self._rule(year)
            if std[1] == 0 or dlt[1] == 0:
                c = (bias, sb, db, None, None)
            else:
                start = self._transition(year, dlt) + dt.timedelta(minutes=bias + sb)
                end = self._transition(year, std) + dt.timedelta(minutes=bias + db)
                c = (bias, sb, db, start, end)
            self._years[year] = c
        return c

    def to_local(self, u):
        """naive UTC → このゾーンの時刻（naive）"""
        bias, sb, db, start, end = self._year((u - dt.timedelta(minutes=self._rule(u.year)[0])).year)
        if start is None:
            dst = False
        elif start < end:
            dst = start <= u < end
        else:
            dst = not (end <= u < start)
        return u - dt.timedelta(minutes=bias + (db if dst else sb))

    def to_utc(self, local):
        """このゾーンの時刻（naive）→ naive UTC。重複する時刻は標準時、欠けた時刻は1時間後として扱う"""
        bias, sb, db, _, _ = self._year(local.year)
        for off in (bias + sb, bias + db):
            u = local + dt.timedelta(minutes=off)
            if self.to_local(u) == local:
                return u
        return self.to_utc(local + dt.timedelta(hours=1))


class LocalZone:
    """タイムゾーン定義を読めないときの代わり（この PC の時刻）"""
    id = ""
    display = "この PC のタイムゾーン"
    base_bias = 0

    @staticmethod
    def to_local(u):
        return utc_to_machine(u)

    @staticmethod
    def to_utc(local):
        return local.astimezone(UTC).replace(tzinfo=None)


def find_zone(zid):
    try:
        return WinZone(zid)
    except OSError:
        return LocalZone()


def system_zones():
    zones = []
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, TZ_KEY) as k:
        i = 0
        while True:
            try:
                name = winreg.EnumKey(k, i)
            except OSError:
                break
            i += 1
            try:
                zones.append(WinZone(name))
            except OSError:
                pass
    zones.sort(key=lambda z: (-z.base_bias, z.display))
    return zones


# ---------- ピーク／オフピーク判定 ----------
def parse_hm(s, fallback):
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", s or "")
    if m and int(m.group(1)) < 24 and int(m.group(2)) < 60:
        return int(m.group(1)) * 60 + int(m.group(2))
    return fallback


class PeakClock:
    # 切り替わり時刻の探索は重いので、次の切り替わりまでは結果を使い回す
    def __init__(self):
        self._key = None
        self._valid_until = None
        self._result = None

    def is_peak(self, s, now_utc):
        """(ピーク中か, 次に状態が切り替わるこの PC の時刻 または None)"""
        key = (s.peak_time_zone, s.peak_start, s.peak_end, s.peak_weekdays_only)
        if key == self._key and self._valid_until is not None and now_utc < self._valid_until:
            return self._result
        zone = find_zone(s.peak_time_zone)
        start = parse_hm(s.peak_start, 5 * 60)
        end = parse_hm(s.peak_end, 11 * 60)
        now = self._in_peak(s, zone, now_utc, start, end)

        # 状態が変わる時刻を1分刻みで探す（最大8日先）
        t = now_utc.replace(second=0, microsecond=0) + dt.timedelta(minutes=1)
        limit = now_utc + dt.timedelta(days=8)
        change = None
        while t < limit:
            if self._in_peak(s, zone, t, start, end) != now:
                change = t
                break
            t += dt.timedelta(minutes=1)
        self._key = key
        self._valid_until = change or now_utc + dt.timedelta(hours=1)
        self._result = (now, utc_to_machine(change) if change else None)
        return self._result

    @staticmethod
    def _in_peak(s, zone, u, start, end):
        z = zone.to_local(u)
        if s.peak_weekdays_only and z.weekday() >= 5:
            return False
        tod = z.hour * 60 + z.minute
        if start <= end:
            return start <= tod < end
        return tod >= start or tod < end  # 日付をまたぐ設定


# ---------- 高DPI対応 ----------
# DPI 非対応のままだと拡大率 100% 超で Windows がビットマップ拡大してぼやけるため、
# モニターごとの DPI 対応を宣言し、描画は自前でスケーリングする。
def enable_dpi_awareness():
    try:
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):  # PER_MONITOR_AWARE_V2
            return
    except Exception:
        pass
    try:
        if shcore is not None and shcore.SetProcessDpiAwareness(2) == 0:  # PER_MONITOR_DPI_AWARE
            return
    except Exception:
        pass
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass


def _monitor(x, y, flags=2):  # MONITOR_DEFAULTTONEAREST
    return user32.MonitorFromPoint(wt.POINT(int(x), int(y)), flags)


def scale_at(x, y):
    """指定位置のモニターの拡大率（1.0 = 100%）"""
    try:
        dx, dy = wt.UINT(), wt.UINT()
        if shcore is not None and shcore.GetDpiForMonitor(_monitor(x, y), 0, ctypes.byref(dx), ctypes.byref(dy)) == 0 \
                and dx.value > 0:
            return dx.value / 96.0
    except Exception:
        pass
    return 1.0


def work_area(x, y, flags=2):
    """(left, top, right, bottom)"""
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    user32.GetMonitorInfoW(_monitor(x, y, flags), ctypes.byref(mi))
    r = mi.rcWork
    return r.left, r.top, r.right, r.bottom


def primary_work_area():
    return work_area(0, 0, 1)  # MONITOR_DEFAULTTOPRIMARY


def is_on_screen(x, y):
    if not _monitor(x, y, 0):  # MONITOR_DEFAULTTONULL
        return False
    l, t, r, b = work_area(x, y)
    return l <= x and t <= y and x + 40 <= r and y + 40 <= b


def window_rect(hwnd):
    rc = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rc))
    return rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top


# ---------- タスクトレイ・メニュー ----------
MF_STRING, MF_CHECKED, MF_SEPARATOR = 0x0, 0x8, 0x800
TPM_RIGHTBUTTON, TPM_RETURNCMD = 0x2, 0x100


def popup_menu(owner, items):
    """ネイティブのメニューをカーソル位置に出し、選ばれた項目の ID（なければ 0）を返す。
    表示先モニターの拡大率に合わせて Windows が描く。items は (ID, 文字, チェック) か None（区切り線）"""
    menu = user32.CreatePopupMenu()
    try:
        for item in items:
            if item is None:
                user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            else:
                cmd, text, checked = item
                user32.AppendMenuW(menu, MF_STRING | (MF_CHECKED if checked else 0), cmd, text)
        pt = wt.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(owner)  # これがないとメニューの外をクリックしても閉じない
        cmd = user32.TrackPopupMenu(menu, TPM_RETURNCMD | TPM_RIGHTBUTTON, pt.x, pt.y, 0, owner, None)
        user32.PostMessageW(owner, 0, 0, 0)  # WM_NULL
        return cmd
    finally:
        user32.DestroyMenu(menu)


def load_icon(size_metric):
    size = user32.GetSystemMetrics(size_metric)
    h = None
    if os.path.exists(ICON_PATH):
        h = user32.LoadImageW(None, ICON_PATH, 1, size, size, 0x10)  # IMAGE_ICON, LR_LOADFROMFILE
    return h or user32.LoadIconW(None, ctypes.c_void_p(32512))  # IDI_APPLICATION


class TrayIcon:
    """タスクトレイのアイコン。通知はメーターのウィンドウ（hwnd）が message で受け取る"""
    NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
    NIF_MESSAGE, NIF_ICON, NIF_TIP = 1, 2, 4

    def __init__(self, hwnd, message, tip):
        self.hwnd = hwnd
        self._message = message
        self._tip = tip
        self._icon = load_icon(49)  # SM_CXSMICON
        self.add()

    def _data(self, flags):
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        nid.uFlags = flags
        nid.uCallbackMessage = self._message
        nid.hIcon = self._icon
        nid.szTip = self._tip[:127]
        return nid

    def add(self):  # エクスプローラーが再起動したときにも呼ぶ
        nid = self._data(self.NIF_MESSAGE | self.NIF_ICON | self.NIF_TIP)
        shell32.Shell_NotifyIconW(self.NIM_ADD, ctypes.byref(nid))

    def set_tip(self, tip):
        self._tip = tip
        nid = self._data(self.NIF_TIP)
        shell32.Shell_NotifyIconW(self.NIM_MODIFY, ctypes.byref(nid))

    def remove(self):
        nid = self._data(0)
        shell32.Shell_NotifyIconW(self.NIM_DELETE, ctypes.byref(nid))


# ---------- 自動起動 ----------
# HKCU の Run キーなので管理者権限は不要
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "ClaudeMeter"
SCRIPT_PATH = os.path.abspath(__file__)


def startup_command():
    exe = sys.executable
    pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")  # コンソール窓を出さない
    if os.path.exists(pyw):
        exe = pyw
    return '"%s" "%s"' % (exe, SCRIPT_PATH)


def is_startup_enabled():
    # exe 版が登録した値（同じ名前）は、このスクリプトを起動しないので未登録として扱う
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            value = winreg.QueryValueEx(k, RUN_NAME)[0]
        return SCRIPT_PATH.lower() in str(value).lower()
    except OSError:
        return False


def is_store_python():
    # Microsoft Store 版の Python はレジストリへの書き込みが自分専用の領域に振り向けられ、Run キーに登録できない
    return "\\windowsapps\\" in sys.executable.lower()


def message_box(text, icon):
    user32.MessageBoxW(None, text, "Claude Meter", icon | 0x40000)  # MB_TOPMOST


def set_startup(enable):
    if enable and is_store_python():
        message_box("Microsoft Store 版の Python では「Windows 起動時に開始」を使えません。\n"
                    "python.org のインストーラーか uv で入れた Python で起動してください。", 0x30)
        return
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            if enable:
                winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, startup_command())
            else:
                try:
                    winreg.DeleteValue(k, RUN_NAME)
                except FileNotFoundError:
                    pass
    except OSError as ex:
        message_box("自動起動の設定に失敗しました: " + str(ex), 0x10)


# ---------- 動作確認用の画面保存 ----------
def capture_png(path, x, y, w, h):
    """画面の指定範囲を PNG に保存する"""
    screen = user32.GetDC(None)
    mem = gdi32.CreateCompatibleDC(screen)
    bmp = gdi32.CreateCompatibleBitmap(screen, w, h)
    old = gdi32.SelectObject(mem, bmp)
    try:
        gdi32.BitBlt(mem, 0, 0, w, h, screen, x, y, 0x00CC0020)  # SRCCOPY
        bi = BITMAPINFOHEADER()
        bi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bi.biWidth, bi.biHeight, bi.biPlanes, bi.biBitCount = w, -h, 1, 32
        buf = ctypes.create_string_buffer(w * h * 4)
        gdi32.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(bi), 0)
    finally:
        gdi32.SelectObject(mem, old)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem)
        user32.ReleaseDC(None, screen)
    raw = buf.raw
    rgb = bytearray(w * h * 3)
    rgb[0::3], rgb[1::3], rgb[2::3] = raw[2::4], raw[1::4], raw[0::4]
    stride = w * 3
    data = b"".join(b"\x00" + bytes(rgb[i * stride:(i + 1) * stride]) for i in range(h))

    def chunk(tag, payload):
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload))

    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(data, 9)) + chunk(b"IEND", b""))


# ---------- ウィンドウ共通 ----------
WS_POPUP, WS_CHILD, WS_VISIBLE, WS_CAPTION, WS_SYSMENU = 0x80000000, 0x40000000, 0x10000000, 0xC00000, 0x80000
WS_TABSTOP, WS_GROUP, WS_VSCROLL = 0x10000, 0x20000, 0x200000
WS_EX_TOPMOST, WS_EX_TOOLWINDOW, WS_EX_LAYERED, WS_EX_CLIENTEDGE = 0x8, 0x80, 0x80000, 0x200
SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_NOACTIVATE = 0x1, 0x2, 0x4, 0x10
SW_HIDE, SW_SHOW, SW_SHOWNOACTIVATE = 0, 5, 4
WM_DESTROY, WM_CLOSE, WM_PAINT, WM_ERASEBKGND, WM_SETFONT = 0x2, 0x10, 0xF, 0x14, 0x30
WM_NCHITTEST, WM_NCDESTROY, WM_NCLBUTTONDBLCLK, WM_NCRBUTTONUP = 0x84, 0x82, 0xA3, 0xA5
WM_COMMAND, WM_TIMER, WM_HSCROLL, WM_CTLCOLORSTATIC = 0x111, 0x113, 0x114, 0x138
WM_EXITSIZEMOVE, WM_DPICHANGED = 0x232, 0x2E0
WM_TRAY, WM_RESULT = 0x8001, 0x8002  # WM_APP + 1, + 2
HWND_TOPMOST, HWND_NOTOPMOST = -1, -2


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [("hdc", wt.HDC), ("fErase", wt.BOOL), ("rcPaint", RECT), ("fRestore", wt.BOOL),
                ("fIncUpdate", wt.BOOL), ("rgbReserved", ctypes.c_byte * 32)]


class ACTCTXW(ctypes.Structure):
    _fields_ = [("cbSize", wt.ULONG), ("dwFlags", wt.DWORD), ("lpSource", wt.LPCWSTR),
                ("wProcessorArchitecture", wt.WORD), ("wLangId", wt.WORD), ("lpAssemblyDirectory", wt.LPCWSTR),
                ("lpResourceName", wt.LPCWSTR), ("lpApplicationName", wt.LPCWSTR), ("hModule", wt.HMODULE)]


class INITCOMMONCONTROLSEX(ctypes.Structure):
    _fields_ = [("dwSize", wt.DWORD), ("dwICC", wt.DWORD)]


_actctx_cookie = ctypes.c_size_t()


def enable_visual_styles():
    """コモンコントロール v6（今どきの見た目）を使うよう、マニフェストを有効にする。失敗しても旧スタイルで動く"""
    try:
        path = os.path.join(APP_DIR, "src", "comctl6.manifest")
        if os.path.exists(path):
            ctx = ACTCTXW()
            ctx.cbSize = ctypes.sizeof(ACTCTXW)
            ctx.lpSource = path
            h = kernel32.CreateActCtxW(ctypes.byref(ctx))
            if h not in (None, 0, ctypes.c_void_p(-1).value):
                kernel32.ActivateActCtx(h, ctypes.byref(_actctx_cookie))
        icc = INITCOMMONCONTROLSEX(ctypes.sizeof(INITCOMMONCONTROLSEX), 0x14)  # ICC_BAR_CLASSES | ICC_UPDOWN_CLASS
        ctypes.WinDLL("comctl32").InitCommonControlsEx(ctypes.byref(icc))
    except Exception:
        pass


def log_exception():
    """ウィンドウプロシージャ内の例外はどこにも出ないので、設定フォルダのファイルに残す"""
    try:
        os.makedirs(Settings.DIR, exist_ok=True)
        with open(os.path.join(Settings.DIR, "error.log"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + traceback.format_exc() + "\n")
    except Exception:
        pass


def send(hwnd, msg, wp=0, lp=0):
    return user32.SendMessageW(hwnd, msg, wp, lp)


def send_text(hwnd, msg, text, wp=0):
    buf = ctypes.create_unicode_buffer(text)
    return user32.SendMessageW(hwnd, msg, wp, ctypes.addressof(buf))


def get_text(hwnd):
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def make_font(face, px, bold=False):
    # 負の高さはピクセル指定（拡大率は呼び出し側で掛ける）
    return gdi32.CreateFontW(-px, 0, 0, 0, 700 if bold else 400, 0, 0, 0, 1, 0, 0, 5, 0, face)  # CLEARTYPE_QUALITY


def colorref(c):
    return c[0] | (c[1] << 8) | (c[2] << 16)


# ---------- GDI+ ----------
# 図形は GDI+ でアンチエイリアスをかけて描く（文字は GDI）
gdiplus = ctypes.WinDLL("gdiplus")
_F = ctypes.c_float
_P = ctypes.c_void_p
_PP = ctypes.POINTER(ctypes.c_void_p)


class GdiplusStartupInput(ctypes.Structure):
    _fields_ = [("GdiplusVersion", ctypes.c_uint32), ("DebugEventCallback", ctypes.c_void_p),
                ("SuppressBackgroundThread", wt.BOOL), ("SuppressExternalCodecs", wt.BOOL)]


for _name, _args in (("GdiplusStartup", (ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(GdiplusStartupInput), _P)),
                     ("GdipCreateFromHDC", (_P, _PP)),
                     ("GdipSetSmoothingMode", (_P, ctypes.c_int)),
                     ("GdipGraphicsClear", (_P, ctypes.c_uint32)),
                     ("GdipCreatePen1", (ctypes.c_uint32, _F, ctypes.c_int, _PP)),
                     ("GdipSetPenStartCap", (_P, ctypes.c_int)),
                     ("GdipSetPenEndCap", (_P, ctypes.c_int)),
                     ("GdipCreateSolidFill", (ctypes.c_uint32, _PP)),
                     ("GdipCreatePath", (ctypes.c_int, _PP)),
                     ("GdipAddPathArc", (_P, _F, _F, _F, _F, _F, _F)),
                     ("GdipClosePathFigure", (_P,)),
                     ("GdipDrawRectangle", (_P, _P, _F, _F, _F, _F)),
                     ("GdipDrawArc", (_P, _P, _F, _F, _F, _F, _F, _F)),
                     ("GdipDrawLine", (_P, _P, _F, _F, _F, _F)),
                     ("GdipFillEllipse", (_P, _P, _F, _F, _F, _F)),
                     ("GdipFillPath", (_P, _P, _P)),
                     ("GdipDeletePen", (_P,)),
                     ("GdipDeleteBrush", (_P,)),
                     ("GdipDeletePath", (_P,)),
                     ("GdipDeleteGraphics", (_P,))):
    _proto(getattr(gdiplus, _name), ctypes.c_int, *_args)

_gdiplus_token = None


def argb(c, a=255):
    return (a << 24) | (c[0] << 16) | (c[1] << 8) | c[2]


class Painter:
    """デバイスコンテキストに GDI+ でアンチエイリアスをかけて図形を描く。描いた順に重なる"""

    def __init__(self, hdc, back):
        global _gdiplus_token
        if _gdiplus_token is None:
            token = ctypes.c_size_t()
            gdiplus.GdiplusStartup(ctypes.byref(token), ctypes.byref(GdiplusStartupInput(1, None, False, False)), None)
            _gdiplus_token = token
        self.g = _P()
        gdiplus.GdipCreateFromHDC(hdc, ctypes.byref(self.g))
        gdiplus.GdipSetSmoothingMode(self.g, 4)  # AntiAlias
        gdiplus.GdipGraphicsClear(self.g, argb(back))

    def close(self):
        gdiplus.GdipDeleteGraphics(self.g)

    def _pen(self, c, width, alpha=255, round_cap=False):
        p = _P()
        gdiplus.GdipCreatePen1(argb(c, alpha), width, 0, ctypes.byref(p))  # UnitWorld
        if round_cap:
            gdiplus.GdipSetPenStartCap(p, 2)  # LineCapRound
            gdiplus.GdipSetPenEndCap(p, 2)
        return p

    def _brush(self, c):
        b = _P()
        gdiplus.GdipCreateSolidFill(argb(c), ctypes.byref(b))
        return b

    def rectangle(self, x, y, w, h, c, width):
        p = self._pen(c, width)
        gdiplus.GdipDrawRectangle(self.g, p, x, y, w, h)
        gdiplus.GdipDeletePen(p)

    def arc(self, x, y, w, h, start, sweep, c, width, alpha=255):
        p = self._pen(c, width, alpha)
        gdiplus.GdipDrawArc(self.g, p, x, y, w, h, start, sweep)
        gdiplus.GdipDeletePen(p)

    def line(self, x1, y1, x2, y2, c, width, round_cap=False):
        p = self._pen(c, width, round_cap=round_cap)
        gdiplus.GdipDrawLine(self.g, p, x1, y1, x2, y2)
        gdiplus.GdipDeletePen(p)

    def ellipse(self, x, y, w, h, c):
        b = self._brush(c)
        gdiplus.GdipFillEllipse(self.g, b, x, y, w, h)
        gdiplus.GdipDeleteBrush(b)

    def round_rect(self, x, y, w, h, c):
        b, path = self._brush(c), _P()
        gdiplus.GdipCreatePath(0, ctypes.byref(path))
        gdiplus.GdipAddPathArc(path, x, y, h, h, 90, 180)
        gdiplus.GdipAddPathArc(path, x + w - h, y, h, h, 270, 180)
        gdiplus.GdipClosePathFigure(path)
        gdiplus.GdipFillPath(self.g, b, path)
        gdiplus.GdipDeletePath(path)
        gdiplus.GdipDeleteBrush(b)


# ---------- 表示 ----------
class Theme:
    BACK = (30, 30, 32)
    TRACK = (58, 58, 62)
    TEXT = (235, 235, 235)
    SUB = (150, 150, 155)
    BORDER = (70, 70, 75)
    OK = (70, 150, 230)  # 70% 未満は青
    WARN = (230, 180, 60)
    DANGER = (225, 80, 80)
    PEAK = (225, 95, 80)
    OFF_PEAK = (90, 190, 120)

    @staticmethod
    def for_percent(p):
        if p >= 90:
            return Theme.DANGER
        if p >= 70:
            return Theme.WARN
        return Theme.OK


def color(c):
    return "#%02x%02x%02x" % c


DOW = "月火水木金土日"


def format_when(t):
    if t.date() == dt.datetime.now().date():
        return t.strftime("%H:%M")
    return "%d/%d(%s) %s" % (t.month, t.day, DOW[t.weekday()], t.strftime("%H:%M"))


def format_when_short(t):
    if t.date() == dt.datetime.now().date():
        return t.strftime("%H:%M")
    return "%d/%d %s" % (t.month, t.day, t.strftime("%H:%M"))


def format_span(d):
    s = d.total_seconds()
    if s < 60:
        return "まもなく"
    if s < 3600:
        return "あと%d分" % (s // 60)
    if s < 86400:
        return "あと%d時間%d分" % (s // 3600, s // 60 % 60)
    return "あと%d日%d時間" % (s // 86400, s // 3600 % 24)


# ---------- 設定画面 ----------
_dialogs = {}  # hwnd → SettingsDialog


def _dialog_wndproc(hwnd, msg, wp, lp):
    d = _dialogs.get(hwnd)
    r = None
    if d is not None:
        try:
            r = d.handle(msg, wp, lp)
        except Exception:
            log_exception()
    if msg == WM_NCDESTROY:
        _dialogs.pop(hwnd, None)
    if r is None:
        return user32.DefWindowProcW(hwnd, msg, wp, lp)
    return r


_dialog_proc = WNDPROC(_dialog_wndproc)  # GC されないよう保持する


class SettingsDialog:
    """Win32 の標準コントロールで作った設定画面。表示先モニターの拡大率で寸法とフォントを決める"""
    CLASS = "ClaudeMeterSettings"
    ID_OK, ID_CANCEL = 1, 2  # IsDialogMessage が Enter / Esc で送る ID
    ID_RESET, ID_STYLE_BAR, ID_STYLE_GAUGE, ID_LAYOUT_H, ID_LAYOUT_V, ID_TZ, ID_WEEKDAYS = range(100, 107)
    ID_TIMES = (110, 111, 112, 113)  # 開始の時・分、終了の時・分
    W, H = 560, 512  # 100% 時のクライアント領域

    def __init__(self, s, startup_enabled, anchor, on_done):
        self.ok = False
        self._on_done = on_done
        self._building = True
        self._closed = False
        wa = work_area(*anchor)
        self.scale = scale_at((wa[0] + wa[2]) // 2, (wa[1] + wa[3]) // 2)
        self.font = make_font("Yu Gothic UI", self.S(12))
        self.bold = make_font("Yu Gothic UI", self.S(12), True)
        self.zones = system_zones()
        self._hinst = kernel32.GetModuleHandleW(None)

        wc = WNDCLASSW()
        wc.lpfnWndProc = _dialog_proc
        wc.hInstance = self._hinst
        wc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(32512))  # IDC_ARROW
        wc.hbrBackground = 16  # COLOR_BTNFACE + 1
        wc.lpszClassName = self.CLASS
        user32.RegisterClassW(ctypes.byref(wc))  # 2回目以降は失敗するが、登録済みなので構わない

        style, ex = WS_POPUP | WS_CAPTION | WS_SYSMENU, WS_EX_TOPMOST  # 常に手前のメーターの裏に隠れないように
        rc = RECT(0, 0, self.S(self.W), self.S(self.H))
        user32.AdjustWindowRectEx(ctypes.byref(rc), style, False, ex)
        w, h = rc.right - rc.left, rc.bottom - rc.top
        x = wa[0] + max(0, (wa[2] - wa[0] - w) // 2)
        y = wa[1] + max(0, (wa[3] - wa[1] - h) // 2)
        self.hwnd = user32.CreateWindowExW(ex, self.CLASS, "Claude Meter の設定", style, x, y, w, h,
                                           None, None, self._hinst, None)
        _dialogs[self.hwnd] = self
        self._build()
        self._load(s, startup_enabled)
        self._building = False
        self._update_local_peak()
        user32.ShowWindow(self.hwnd, SW_SHOW)
        user32.SetForegroundWindow(self.hwnd)

    def S(self, v):
        return int(round(v * self.scale))

    def _ctl(self, cls, text, style, x, y, w, h, cid=0, ex=0, bold=False):
        S = self.S
        hwnd = user32.CreateWindowExW(ex, cls, text, WS_CHILD | WS_VISIBLE | style, S(x), S(y), S(w), S(h),
                                      self.hwnd, cid, self._hinst, None)
        send(hwnd, WM_SETFONT, self.bold if bold else self.font, 1)
        return hwnd

    def _label(self, text, x, y, w=140, h=22, bold=False):
        return self._ctl("STATIC", text, 0x200, x, y, w, h, bold=bold)  # SS_CENTERIMAGE（縦中央）

    def _check(self, text, x, y, w, cid=0, group=False):
        return self._ctl("BUTTON", text, 0x3 | WS_TABSTOP | (WS_GROUP if group else 0), x, y, w, 22, cid)  # AUTOCHECKBOX

    def _radio(self, text, x, y, w, cid, group=False):
        return self._ctl("BUTTON", text, 0x9 | (WS_GROUP | WS_TABSTOP if group else 0), x, y, w, 22, cid)  # AUTORADIO

    def _combo(self, x, y, w, cid, items, drop_h=200):
        h = self._ctl("COMBOBOX", "", 0x3 | WS_TABSTOP | WS_VSCROLL, x, y, w, drop_h, cid)  # CBS_DROPDOWNLIST
        for it in items:
            send_text(h, 0x143, it)  # CB_ADDSTRING
        return h

    def _build(self):
        L, C = 26, 170  # ラベルの列と入力欄の列
        self._label("更新", 14, 10, bold=True)
        self._label("更新間隔", L, 38)
        self.refresh = self._ctl("EDIT", "", 0x2000 | 0x80 | WS_TABSTOP, C, 38, 50, 22, ex=WS_EX_CLIENTEDGE)  # ES_NUMBER
        self.refresh_spin = self._ctl("msctls_updown32", "", 0x2 | 0x4 | 0x10 | 0x20, 0, 0, 0, 0)  # SETBUDDYINT|ALIGNRIGHT|AUTOBUDDY|ARROWKEYS
        send(self.refresh_spin, 0x46F, 1, 60)  # UDM_SETRANGE32
        self._label("分ごと", C + 60, 38, 60)

        self._label("ピークタイム", 14, 76, bold=True)
        self._label("基準タイムゾーン", L, 104)
        self.tz_box = self._combo(C, 104, 376, self.ID_TZ, [z.display for z in self.zones], 300)
        self._label("時間帯", L, 138)
        hours = ["%02d" % i for i in range(24)]
        minutes = ["%02d" % i for i in range(60)]
        ids = self.ID_TIMES
        self.start_h = self._combo(C, 138, 52, ids[0], hours)
        self._label(":", C + 54, 138, 8)
        self.start_m = self._combo(C + 64, 138, 52, ids[1], minutes)
        self._label("〜", C + 124, 138, 26)
        self.end_h = self._combo(C + 156, 138, 52, ids[2], hours)
        self._label(":", C + 210, 138, 8)
        self.end_m = self._combo(C + 220, 138, 52, ids[3], minutes)
        self.weekdays_only = self._check("平日のみ（土日はオフピーク）", C, 172, 376, self.ID_WEEKDAYS)
        self.local_peak = self._label("", C, 198, 376)

        self._label("表示", 14, 232, bold=True)
        self._label("表示形式", L, 258)
        self.style_bar = self._radio("バー", C, 258, 60, self.ID_STYLE_BAR, True)
        self.style_gauge = self._radio("スピードメーター", C + 66, 258, 150, self.ID_STYLE_GAUGE)
        self._label("メーターの並び", L, 284)
        self.layout_h = self._radio("横並び", C, 284, 76, self.ID_LAYOUT_H, True)
        self.layout_v = self._radio("縦並び", C + 82, 284, 76, self.ID_LAYOUT_V)
        self.gauge_sweep = self._check("起動時に針を最大まで振り切る（スイープ）", C, 310, 316, group=True)
        self.show_fable = self._check("週間制限（Fable）を表示", C, 334, 316)
        self.show_credits = self._check("追加クレジットを表示（有効なときのみ）", C, 358, 316)
        self.top_most = self._check("常に手前に表示", C, 382, 316)
        self._label("不透明度", L, 410)
        self.opacity = self._ctl("msctls_trackbar32", "", 0x1 | WS_TABSTOP, C, 408, 220, 28)  # TBS_AUTOTICKS
        send(self.opacity, 0x406, 1, 30 | (100 << 16))  # TBM_SETRANGE 30〜100
        send(self.opacity, 0x414, 10)  # TBM_SETTICFREQ
        self.opacity_label = self._label("", C + 228, 410, 50)
        self.startup = self._check("Windows 起動時に開始", C, 440, 316)

        bw, bh, by = 90, 28, self.H - 28 - 14
        self._ctl("BUTTON", "キャンセル", WS_TABSTOP, self.W - 14 - bw, by, bw, bh, self.ID_CANCEL)
        self._ctl("BUTTON", "OK", 0x1 | WS_TABSTOP, self.W - 14 - bw * 2 - 8, by, bw, bh, self.ID_OK)  # DEFPUSHBUTTON
        self._ctl("BUTTON", "既定に戻す", WS_TABSTOP, self.W - 14 - bw * 3 - 16, by, bw, bh, self.ID_RESET)

    def _checked(self, h):
        return send(h, 0xF0) == 1  # BM_GETCHECK

    def _set_checked(self, h, v):
        send(h, 0xF1, 1 if v else 0)  # BM_SETCHECK

    def _load(self, s, startup_enabled):
        user32.SetWindowTextW(self.refresh, str(min(60, max(1, s.refresh_minutes))))
        idx = next((i for i, z in enumerate(self.zones) if z.id == s.peak_time_zone), 0)
        send(self.tz_box, 0x14E, idx)  # CB_SETCURSEL
        for h, m, hm in ((self.start_h, self.start_m, s.peak_start), (self.end_h, self.end_m, s.peak_end)):
            v = parse_hm(hm, 0)
            send(h, 0x14E, v // 60)
            send(m, 0x14E, v % 60)
        self._set_checked(self.weekdays_only, s.peak_weekdays_only)
        gauge = s.style == "gauge"
        self._set_checked(self.style_bar, not gauge)
        self._set_checked(self.style_gauge, gauge)
        self._set_checked(self.layout_h, not s.gauge_vertical)
        self._set_checked(self.layout_v, s.gauge_vertical)
        self._set_checked(self.show_fable, s.show_fable)
        self._set_checked(self.show_credits, s.show_credits)
        self._set_checked(self.gauge_sweep, s.gauge_sweep)
        self._set_checked(self.top_most, s.top_most)
        send(self.opacity, 0x405, 1, int(round(min(1.0, max(0.3, s.opacity)) * 100)))  # TBM_SETPOS
        self._update_opacity_label()
        self._set_checked(self.startup, startup_enabled)
        self._update_layout_enabled()

    def apply_to(self, s):
        try:
            s.refresh_minutes = min(60, max(1, int(get_text(self.refresh))))
        except ValueError:
            pass
        i = send(self.tz_box, 0x147)  # CB_GETCURSEL
        if self.zones and 0 <= i < len(self.zones):
            s.peak_time_zone = self.zones[i].id
        s.peak_start = self._time(self.start_h, self.start_m)
        s.peak_end = self._time(self.end_h, self.end_m)
        s.peak_weekdays_only = self._checked(self.weekdays_only)
        s.style = "gauge" if self._checked(self.style_gauge) else "bar"
        s.gauge_vertical = self._checked(self.layout_v)
        s.show_fable = self._checked(self.show_fable)
        s.show_credits = self._checked(self.show_credits)
        s.gauge_sweep = self._checked(self.gauge_sweep)
        s.top_most = self._checked(self.top_most)
        s.opacity = self._opacity_percent() / 100.0

    @property
    def startup_enabled(self):
        return self._checked(self.startup)

    def _time(self, h, m):
        return "%02d:%02d" % (max(0, send(h, 0x147)), max(0, send(m, 0x147)))

    def _opacity_percent(self):
        return int(send(self.opacity, 0x400))  # TBM_GETPOS

    def _update_opacity_label(self):
        user32.SetWindowTextW(self.opacity_label, "%d%%" % self._opacity_percent())

    # 並びとスイープの指定はスピードメーターのときだけ意味がある
    def _update_layout_enabled(self):
        on = self._checked(self.style_gauge)
        for h in (self.layout_h, self.layout_v, self.gauge_sweep):
            user32.EnableWindow(h, on)

    # 選んだタイムゾーンの時間帯が、この PC の時刻で今日何時になるかを示す
    def _update_local_peak(self):
        if self._building:
            return
        i = send(self.tz_box, 0x147)
        if not self.zones or not 0 <= i < len(self.zones):
            user32.SetWindowTextW(self.local_peak, "")
            return
        zone = self.zones[i]
        today_there = zone.to_local(utc_now()).date()
        ps = parse_hm(self._time(self.start_h, self.start_m), 0)
        pe = parse_hm(self._time(self.end_h, self.end_m), 0)
        base = dt.datetime.combine(today_there, dt.time())
        s = utc_to_machine(zone.to_utc(base + dt.timedelta(minutes=ps)))
        e = utc_to_machine(zone.to_utc(base + dt.timedelta(minutes=pe)))
        if e <= s:
            e += dt.timedelta(days=1)
        user32.SetWindowTextW(
            self.local_peak,
            "この PC の時刻では " + s.strftime("%H:%M") + "〜" + ("翌" if e.date() > s.date() else "")
            + e.strftime("%H:%M") + ("（基準タイムゾーンの平日のみ）" if self._checked(self.weekdays_only) else "（毎日）"))

    def _reset(self):
        self._building = True
        self._load(Settings(), self.startup_enabled)
        self._building = False
        self._update_local_peak()

    def handle(self, msg, wp, lp):
        """処理したら結果を、そうでなければ None を返す（None なら既定の処理に回る）"""
        if msg == WM_COMMAND:
            cid, code = wp & 0xFFFF, (wp >> 16) & 0xFFFF
            if cid == self.ID_OK:
                self._ok()
            elif cid == self.ID_CANCEL:
                self._cancel()
            elif cid == self.ID_RESET:
                self._reset()
            elif cid in (self.ID_STYLE_BAR, self.ID_STYLE_GAUGE):
                self._update_layout_enabled()
            elif cid == self.ID_WEEKDAYS:
                self._update_local_peak()
            elif (cid == self.ID_TZ or cid in self.ID_TIMES) and code == 1:  # CBN_SELCHANGE
                self._update_local_peak()
            return 0
        if msg == WM_HSCROLL:
            self._update_opacity_label()
            return 0
        if msg == WM_CLOSE:
            self._cancel()
            return 0
        if msg == WM_CTLCOLORSTATIC and lp == getattr(self, "local_peak", None):
            gdi32.SetTextColor(wp, colorref((100, 100, 100)))
            gdi32.SetBkMode(wp, 1)  # TRANSPARENT
            return user32.GetSysColorBrush(15) or 0  # COLOR_BTNFACE
        return None

    def _ok(self):
        self.ok = True
        self._close()

    def _cancel(self):
        self._close()

    def _close(self):
        if self._closed:
            return
        self._closed = True
        user32.ShowWindow(self.hwnd, SW_HIDE)
        self._on_done(self)  # コントロールの値を読むので、破棄する前に呼ぶ
        user32.DestroyWindow(self.hwnd)
        for f in (self.font, self.bold):
            gdi32.DeleteObject(f)




_app = None


def _main_wndproc(hwnd, msg, wp, lp):
    r = None
    if _app is not None:
        try:
            r = _app.handle(hwnd, msg, wp, lp)
        except Exception:
            log_exception()
    if r is None:
        return user32.DefWindowProcW(hwnd, msg, wp, lp)
    return r


_main_proc = WNDPROC(_main_wndproc)  # GC されないよう保持する


class MeterApp:
    CLASS = "ClaudeMeterWindow"
    GAUGE_CELL, GAUGE_ROW = 130, 134
    SMALL_CELL, SMALL_ROW = 73, 94  # 半分の大きさのスピードメーター（週間制限（Fable）・追加クレジット）
    # 起動時のスイープ（針が一度最大まで振り切ってから実際の値に戻る）
    SWEEP_UP, SWEEP_HOLD, SWEEP_DOWN = 0.7, 0.2, 0.8  # 秒
    # スピードメーター: 左下(0%)から右下(100%)まで 240° の文字盤と針（角度は時計回り、3時方向が 0°）
    GAUGE_START, GAUGE_SWEEP = 150.0, 240.0
    CMD_REFRESH, CMD_TOPMOST, CMD_STARTUP, CMD_TOGGLE, CMD_SETTINGS, CMD_EXIT = range(1, 7)
    TIMER_CLOCK, TIMER_REFRESH, TIMER_SWEEP, TIMER_SNAPSHOT = 1, 2, 3, 4

    # snapshot_path を指定すると1回取得して描画を PNG に保存し終了する（動作確認用）。
    # forced_scale > 0 ならモニターの拡大率の代わりにその倍率で描く。
    # snapshot_style は表示形式の上書き（例: "gauge,vertical,nofable,nocredits"。保存はしない）。
    def __init__(self, snapshot_path=None, forced_scale=0.0, snapshot_style=None):
        global _app
        _app = self
        self.hwnd = None
        self.snapshot_path = snapshot_path
        self.settings = Settings.load()
        if snapshot_style is not None:
            opts = snapshot_style.split(",")
            self.settings.style = "gauge" if "gauge" in opts else "bar"
            self.settings.gauge_vertical = "vertical" in opts
            self.settings.show_fable = "nofable" not in opts
            self.settings.show_credits = "nocredits" not in opts
        self.events = queue.Queue()  # 取得スレッドからウィンドウのスレッドへの受け渡し
        self.last = None
        self.fetching = False
        self.sweeping = False
        self.sweep_t0 = 0.0
        self.peak = PeakClock()
        self.settings_dialog = None
        self.scale_forced = forced_scale > 0
        self.scale = 1.0
        self.fonts = {}
        self.hdc = None
        self.painter = None
        self.tray = None
        self.taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")

        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSW()
        wc.lpfnWndProc = _main_proc
        wc.hInstance = hinst
        wc.hIcon = load_icon(11)  # SM_CXICON
        wc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(32512))  # IDC_ARROW
        wc.lpszClassName = self.CLASS
        user32.RegisterClassW(ctypes.byref(wc))

        s = self.settings
        on_screen = is_on_screen(s.x, s.y)
        wa = primary_work_area()
        self.apply_scale(forced_scale if forced_scale > 0
                         else scale_at(*((s.x, s.y) if on_screen else (wa[2] - 1, wa[3] - 1))))
        w, h = self.size()
        x, y = (s.x, s.y) if on_screen else (wa[2] - w - self.S(16), wa[3] - h - self.S(16))
        # 枠なしの小窓。ツールウィンドウにしてタスクバーと Alt+Tab に出さない。不透明度はレイヤードウィンドウで掛ける
        ex = WS_EX_TOOLWINDOW | WS_EX_LAYERED | (WS_EX_TOPMOST if s.top_most else 0)
        self.hwnd = user32.CreateWindowExW(ex, self.CLASS, "Claude Meter", WS_POPUP, x, y, w, h,
                                           None, None, hinst, None)
        self.set_opacity(1.0 if snapshot_path else s.opacity)

        if snapshot_path is None:
            self.tray = TrayIcon(self.hwnd, WM_TRAY, "Claude Meter")

        self._schedule_refresh()
        user32.SetTimer(self.hwnd, self.TIMER_CLOCK, 30 * 1000, None)  # 残り時間とピーク表示の更新
        user32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)
        user32.UpdateWindow(self.hwnd)
        self.start_sweep()
        self.refresh()

    # 座標とフォントは 100% 時の値で書き、S() で現在の拡大率に合わせる
    def S(self, v):
        return int(round(v * self.scale))

    @property
    def is_gauge(self):
        return self.settings.style == "gauge"

    @property
    def is_vertical(self):
        return self.is_gauge and self.settings.gauge_vertical

    @property
    def meter_count(self):
        return len(self.meters())

    # 表示するメーター（ラベル, 値, 小さく描くか）の一覧。追加クレジットは有効なアカウントでだけ出す。
    # スピードメーター表示では週間制限（Fable）と追加クレジットを半分の大きさにして、最後に横に並べる
    def meters(self):
        last = self.last
        small = self.is_gauge
        m = [("5時間制限", last.five_hour if last else None, False),
             ("週間制限", last.weekly if last else None, False)]
        if self.settings.show_fable:
            m.append(("Fable" if small else "週間制限（Fable）", last.weekly_fable if last else None, small))
        if self.settings.show_credits and last is not None and last.credits.present:
            m.append(("追加" if small else "追加クレジット", last.credits, small))
        return m

    def size(self):
        big = sum(1 for m in self.meters() if not m[2])
        small = self.meter_count - big
        if not self.is_gauge:
            w, h = 260, 34 + 46 * self.meter_count + 50
        elif self.is_vertical:
            # メーター部の下にピーク表示（縦並びは2行）とエラー行が入る
            w, h = 24 + 146, 34 + self.GAUGE_ROW * big + (self.SMALL_ROW if small else 0) + 56
        else:
            w, h = 24 + self.GAUGE_CELL * big + self.SMALL_CELL * small, 214
        return self.S(w), self.S(h)

    def apply_scale(self, scale):
        self.scale = scale
        for f in self.fonts.values():
            gdi32.DeleteObject(f)
        self.fonts = {"title": make_font("Yu Gothic UI", self.S(12), True),
                      "label": make_font("Yu Gothic UI", self.S(12)),
                      "pct": make_font("Segoe UI", self.S(13.33), True),
                      "small": make_font("Yu Gothic UI", self.S(10.67))}

    # ---- メッセージ ----
    def handle(self, hwnd, msg, wp, lp):
        """処理したら結果を、そうでなければ None を返す（None なら既定の処理に回る）"""
        if self.hwnd is None:
            return None  # ウィンドウの作成中
        if msg == WM_PAINT:
            self.on_paint(hwnd)
            return 0
        if msg == WM_ERASEBKGND:
            return 1
        if msg == WM_NCHITTEST:
            # どこをつかんでも移動できるよう、クライアント領域をタイトルバー扱いにする
            hit = user32.DefWindowProcW(hwnd, msg, wp, lp)
            return 2 if hit == 1 else hit  # HTCLIENT → HTCAPTION
        if msg == WM_NCLBUTTONDBLCLK:
            self.refresh()  # 既定のダブルクリック（最大化）は行わない
            return 0
        if msg == WM_NCRBUTTONUP:
            self.run_menu()
            return 0
        if msg == WM_EXITSIZEMOVE:
            self.check_dpi()
            self.save_position()
            return 0
        if msg == WM_DPICHANGED:
            if not self.scale_forced:
                self.apply_scale((wp & 0xFFFF) / 96.0)
                rc = ctypes.cast(lp, ctypes.POINTER(RECT)).contents
                w, h = self.size()
                user32.SetWindowPos(hwnd, None, rc.left, rc.top, w, h, SWP_NOZORDER | SWP_NOACTIVATE)
                self.redraw()
            return 0
        if msg == WM_TIMER:
            self.on_timer(wp)
            return 0
        if msg == WM_TRAY:
            event = lp & 0xFFFF
            if event == 0x0202:  # WM_LBUTTONUP
                self.toggle_visible()
            elif event == 0x0205:  # WM_RBUTTONUP
                self.run_menu()
            return 0
        if msg == WM_RESULT:
            try:
                while True:
                    self.on_result(self.events.get_nowait())
            except queue.Empty:
                pass
            return 0
        if msg == self.taskbar_created:  # エクスプローラーが再起動したらアイコンを登録し直す
            if self.tray:
                self.tray.add()
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return None

    def on_timer(self, timer_id):
        if timer_id == self.TIMER_CLOCK:
            self.check_dpi()
            self.redraw()
            self.update_tray_text()
        elif timer_id == self.TIMER_REFRESH:
            self.refresh()
        elif timer_id == self.TIMER_SWEEP:
            if time.perf_counter() - self.sweep_t0 >= self.SWEEP_UP + self.SWEEP_HOLD + self.SWEEP_DOWN:
                self.sweeping = False
                user32.KillTimer(self.hwnd, self.TIMER_SWEEP)
            self.redraw()
        elif timer_id == self.TIMER_SNAPSHOT:
            user32.KillTimer(self.hwnd, self.TIMER_SNAPSHOT)
            self.save_snapshot()

    def run(self):
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            dlg = self.settings_dialog
            if dlg is not None and user32.IsDialogMessageW(dlg.hwnd, ctypes.byref(msg)):
                continue  # 設定画面の Tab / Enter / Esc
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    # ---- 取得 ----
    def _schedule_refresh(self):
        user32.SetTimer(self.hwnd, self.TIMER_REFRESH, self.settings.refresh_minutes * 60 * 1000, None)

    def refresh(self):
        if self.fetching:
            return
        self.fetching = True
        self.redraw()
        threading.Thread(target=self._fetch, daemon=True).start()

    def _fetch(self):
        self.events.put(UsageClient.fetch())
        user32.PostMessageW(self.hwnd, WM_RESULT, 0, 0)

    def on_result(self, r):
        count = self.meter_count
        # 失敗時は前回値を残してエラーだけ差し替える
        if r.error is not None and self.last is not None and self.last.error is None:
            self.last.error = r.error
        else:
            self.last = r
        self.fetching = False
        if self.meter_count != count:  # 追加クレジットの有無が変わったら大きさを合わせる
            self.resize()
            self.keep_on_screen()  # 動作確認では位置を保存しない（save_position が何もしない）
        else:
            self.redraw()
        self.update_tray_text()
        if self.snapshot_path:
            user32.SetTimer(self.hwnd, self.TIMER_SNAPSHOT, 500, None)

    def save_snapshot(self):
        user32.UpdateWindow(self.hwnd)
        x, y, w, h = window_rect(self.hwnd)
        capture_png(self.snapshot_path, x, y, w, h)
        with open(self.snapshot_path + ".txt", "w", encoding="utf-8") as f:
            f.write("scale=%s monitor=%s size=%dx%d %s\n%s" % (self.scale, scale_at(x, y), w, h,
                                                               self.last.error or "", self.last.raw_body or ""))
        self.exit()

    # ---- メニュー・ウィンドウ操作 ----
    def menu_items(self):
        return [(self.CMD_REFRESH, "今すぐ更新", False),
                (self.CMD_TOPMOST, "常に手前に表示", self.settings.top_most),
                (self.CMD_STARTUP, "Windows 起動時に開始", is_startup_enabled()),
                (self.CMD_TOGGLE, "表示／非表示", False),
                (self.CMD_SETTINGS, "設定...", False),
                None,
                (self.CMD_EXIT, "終了", False)]

    def run_menu(self):
        cmd = popup_menu(self.hwnd, self.menu_items())
        if cmd:
            self.run_command(cmd)

    def run_command(self, cmd):
        if cmd == self.CMD_REFRESH:
            self.refresh()
        elif cmd == self.CMD_TOPMOST:
            self.toggle_top_most()
        elif cmd == self.CMD_STARTUP:
            set_startup(not is_startup_enabled())
        elif cmd == self.CMD_TOGGLE:
            self.toggle_visible()
        elif cmd == self.CMD_SETTINGS:
            self.show_settings()
        elif cmd == self.CMD_EXIT:
            self.exit()

    def set_top_most(self, on):
        user32.SetWindowPos(self.hwnd, ctypes.c_void_p(HWND_TOPMOST if on else HWND_NOTOPMOST), 0, 0, 0, 0,
                            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)

    def set_opacity(self, opacity):
        user32.SetLayeredWindowAttributes(self.hwnd, 0, int(round(255 * opacity)), 2)  # LWA_ALPHA

    # 拡大率の違うモニターへ移ったら描き直す（WM_DPICHANGED が来ない場合の保険）
    def check_dpi(self):
        if self.scale_forced:
            return
        x, y, w, h = window_rect(self.hwnd)
        new = scale_at(x + w // 2, y + h // 2)
        if abs(new - self.scale) > 0.01:
            self.apply_scale(new)
            self.resize()

    def resize(self):
        w, h = self.size()
        user32.SetWindowPos(self.hwnd, None, 0, 0, w, h, SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE)
        self.redraw()

    def save_position(self):
        if self.snapshot_path:
            return  # 動作確認では設定を書き換えない
        x, y, _, _ = window_rect(self.hwnd)
        self.settings.x, self.settings.y = x, y
        self.settings.save()

    def toggle_top_most(self):
        self.settings.top_most = not self.settings.top_most
        self.set_top_most(self.settings.top_most)
        self.settings.save()

    def toggle_visible(self):
        if user32.IsWindowVisible(self.hwnd):
            user32.ShowWindow(self.hwnd, SW_HIDE)
        else:
            user32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)
            self.set_top_most(self.settings.top_most)
            self.refresh()

    # 表示形式の切り替えで大きさが変わったとき、画面外にはみ出さないよう戻す
    def keep_on_screen(self):
        x, y, w, h = window_rect(self.hwnd)
        l, t, r, b = work_area(x + w // 2, y + h // 2)
        nx = max(l, min(x, r - w))
        ny = max(t, min(y, b - h))
        user32.SetWindowPos(self.hwnd, None, nx, ny, 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)
        self.save_position()

    def show_settings(self):
        if self.settings_dialog is not None:
            user32.SetForegroundWindow(self.settings_dialog.hwnd)
            return
        x, y, w, h = window_rect(self.hwnd)
        self.settings_dialog = SettingsDialog(self.settings, is_startup_enabled(), (x + w // 2, y + h // 2),
                                              self._settings_done)

    def _settings_done(self, dlg):
        self.settings_dialog = None
        if not dlg.ok:
            return
        was_gauge = self.is_gauge
        dlg.apply_to(self.settings)
        self.settings.save()
        self._schedule_refresh()
        self.set_top_most(self.settings.top_most)
        self.set_opacity(self.settings.opacity)
        self.peak = PeakClock()
        self.resize()
        self.keep_on_screen()
        if not was_gauge and self.is_gauge:
            self.start_sweep()
        if dlg.startup_enabled != is_startup_enabled():
            set_startup(dlg.startup_enabled)

    def exit(self):
        if self.tray:
            self.tray.remove()
        self.save_position()
        user32.DestroyWindow(self.hwnd)

    def update_tray_text(self):
        if self.last is None or self.tray is None:
            return
        t = "Claude"
        if self.last.five_hour.present:
            t += " 5h:%d%%" % round(self.last.five_hour.utilization)
        if self.last.weekly.present:
            t += " 週:%d%%" % round(self.last.weekly.utilization)
        if self.settings.show_fable and self.last.weekly_fable.present:
            t += " Fable:%d%%" % round(self.last.weekly_fable.utilization)
        if self.settings.show_credits and self.last.credits.present:
            t += " 追加:%d%%" % round(self.last.credits.utilization)
        if self.last.source:
            t += "（%s経由）" % self.last.source
        self.tray.set_tip(t)

    # ---- スイープ ----
    def start_sweep(self):
        if not self.is_gauge or not self.settings.gauge_sweep or self.snapshot_path:
            return
        self.sweeping = True
        self.sweep_t0 = time.perf_counter()
        user32.SetTimer(self.hwnd, self.TIMER_SWEEP, 15, None)

    # 経過時間に応じた針の位置。上りは 0→100%、下りは 100%→target
    def sweep_value(self, target):
        t = time.perf_counter() - self.sweep_t0
        if t < self.SWEEP_UP:
            return 100 * self._ease(t / self.SWEEP_UP)
        if t < self.SWEEP_UP + self.SWEEP_HOLD:
            return 100
        k = min(1.0, (t - self.SWEEP_UP - self.SWEEP_HOLD) / self.SWEEP_DOWN)
        return 100 + (target - 100) * self._ease(k)

    @staticmethod
    def _ease(x):
        return 4 * x * x * x if x < 0.5 else 1 - (-2 * x + 2) ** 3 / 2  # easeInOutCubic

    # ---- 描画 ----
    def redraw(self):
        if self.hwnd:
            user32.InvalidateRect(self.hwnd, None, False)

    def on_paint(self, hwnd):
        ps = PAINTSTRUCT()
        hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
        try:
            # ちらつかないよう、メモリ上のビットマップに描いてから転送する
            w, h = self.size()
            mem = gdi32.CreateCompatibleDC(hdc)
            bmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
            old = gdi32.SelectObject(mem, bmp)
            try:
                self.draw(mem, w, h)
                gdi32.BitBlt(hdc, 0, 0, w, h, mem, 0, 0, 0x00CC0020)  # SRCCOPY
            finally:
                gdi32.SelectObject(mem, old)
                gdi32.DeleteObject(bmp)
                gdi32.DeleteDC(mem)
        finally:
            user32.EndPaint(hwnd, ctypes.byref(ps))

    def text(self, s, font, c, x, y, anchor="nw"):
        hdc = self.hdc
        gdi32.SelectObject(hdc, self.fonts[font])
        gdi32.SetTextColor(hdc, colorref(c))
        gdi32.SetBkMode(hdc, 1)  # TRANSPARENT
        gdi32.SetTextAlign(hdc, {"nw": 0, "ne": 2, "n": 6}[anchor])  # TA_LEFT / TA_RIGHT / TA_CENTER（上端基準）
        gdi32.TextOutW(hdc, int(x), int(y), s, len(s))

    def measure(self, s, font):
        gdi32.SelectObject(self.hdc, self.fonts[font])
        size = wt.SIZE()
        gdi32.GetTextExtentPoint32W(self.hdc, s, len(s), ctypes.byref(size))
        return size.cx

    def draw(self, hdc, cw_, ch_):
        S = self.S
        self.hdc = hdc
        pad = S(12)
        w = cw_ - pad * 2
        self.painter = Painter(hdc, Theme.BACK)
        try:
            self.painter.rectangle(0, 0, cw_ - 1, ch_ - 1, Theme.BORDER, max(1, S(1)))

            # ヘッダー
            self.text("Claude Meter", "title", Theme.TEXT, pad, S(8))
            status = "更新中…" if self.fetching else (self.last.fetched_at.strftime("%H:%M") + " 更新" if self.last else "")
            self.text(status, "small", Theme.SUB, pad + w, S(10), "ne")

            meters = self.meters()
            big = [m for m in meters if not m[2]]
            small = [m for m in meters if m[2]]

            y = S(34)
            if self.is_gauge:
                sw = S(self.SMALL_CELL)
                if self.is_vertical:
                    for label, win, _ in big:
                        self.draw_gauge(label, win, pad, y, w)
                        y += S(self.GAUGE_ROW)
                    x0 = pad + (w - sw * len(small)) // 2  # 小さいメーターは中央に寄せて横に並べる
                    for i, (label, win, _) in enumerate(small):
                        self.draw_gauge(label, win, x0 + sw * i, y, sw, True)
                    if small:
                        y += S(self.SMALL_ROW)
                else:
                    cw = (w - sw * len(small)) // len(big)
                    for i, (label, win, _) in enumerate(big):
                        self.draw_gauge(label, win, pad + cw * i, y, cw)
                    oy = S(self.GAUGE_ROW - self.SMALL_ROW) // 2  # 大きいメーターと上下の中央をそろえる
                    for i, (label, win, _) in enumerate(small):
                        self.draw_gauge(label, win, pad + cw * len(big) + sw * i, y + oy, sw, True)
                    y += S(self.GAUGE_ROW)
            else:
                for label, win, _ in meters:
                    self.draw_meter(label, win, pad, y, w)
                    y += S(46)

            # ピーク／オフピーク
            peak, change = self.peak.is_peak(self.settings, utc_now())
            c = Theme.PEAK if peak else Theme.OFF_PEAK
            self.painter.ellipse(pad, y + S(4), S(10), S(10), c)
            self.text("ピークタイム" if peak else "オフピーク", "title", c, pad + S(15), y)
            if change is not None:
                when = ("終了 " if peak else "開始 ") + format_when(change) + "（" + format_span(change - dt.datetime.now()) + "）"
                # 縦並びは幅が狭いので2行目に出す
                if self.is_vertical:
                    self.text(when, "small", Theme.SUB, pad + S(15), y + S(19))
                else:
                    self.text(when, "small", Theme.SUB, pad + w, y + S(2), "ne")

            if self.last is not None and self.last.error is not None:
                self.text(self.ellipsis(self.last.error, "small", w), "small", Theme.WARN, pad, ch_ - S(20))
        finally:
            self.painter.close()

    def ellipsis(self, s, font, width):
        if self.measure(s, font) <= width:
            return s
        while s and self.measure(s + "…", font) > width:
            s = s[:-1]
        return s + "…"

    def draw_meter(self, label, win, x, y, w):
        S = self.S
        self.text(label, "label", Theme.TEXT, x, y)
        has = win is not None and win.present
        pct = win.utilization if has else 0.0
        self.text("%d%%" % round(pct) if has else "—", "pct", Theme.for_percent(pct) if has else Theme.SUB,
                  x + w, y - S(2), "ne")

        bar_h = S(7)
        self.painter.round_rect(x, y + S(20), w, bar_h, Theme.TRACK)
        if has and pct > 0:
            fw = int(max(bar_h, min(w, w * pct / 100.0)))
            self.painter.round_rect(x, y + S(20), fw, bar_h, Theme.for_percent(pct))

        if win is None:
            sub = ""
        elif not has:
            sub = "データなし"
        elif win.detail:
            sub = " / ".join(win.detail)
        elif win.resets_at is not None:
            sub = "リセット " + format_when(win.resets_at) + "（" + format_span(win.resets_at - dt.datetime.now()) + "）"
        else:
            sub = "未使用"
        self.text(sub, "small", Theme.SUB, x, y + S(29))

    def angle(self, pct):
        return self.GAUGE_START + self.GAUGE_SWEEP * pct / 100

    def arc(self, cx, cy, r, start, sweep, c, width, alpha=255):
        self.painter.arc(cx - r, cy - r, r * 2, r * 2, start, sweep, c, width, alpha)

    # small=True なら文字盤を半分の大きさにし、ラベルと下の2行を小さい文字で詰めて描く
    def draw_gauge(self, label, win, x, y, cw, small=False):
        k = 0.5 if small else 1.0
        S = lambda v: self.S(v * k)  # 文字盤の寸法は k 倍
        pt = self.painter
        has = win is not None and win.present
        pct = max(0.0, min(100.0, win.utilization)) if has else 0.0
        lit = has or self.sweeping  # スイープ中はデータ未取得でも文字盤を点灯させる
        if self.sweeping:
            pct = self.sweep_value(pct)
        r = S(44)
        cx, cy = x + cw / 2, y + r + self.S(4)

        # 目盛りの外側に 70〜90% を黄、90〜100% を赤の帯で示す
        zr = r + max(2, S(4))
        zw = max(1, S(2))
        self.arc(cx, cy, zr, self.angle(70), self.GAUGE_SWEEP * 0.2, Theme.WARN, zw, 150)
        self.arc(cx, cy, zr, self.angle(90), self.GAUGE_SWEEP * 0.1, Theme.DANGER, zw, 170)

        self.arc(cx, cy, r, self.GAUGE_START, self.GAUGE_SWEEP, Theme.TRACK, S(7))
        value_sweep = self.GAUGE_SWEEP * pct / 100
        if lit and value_sweep >= 0.5:  # GDI+ は極小角度の DrawArc で失敗することがある
            self.arc(cx, cy, r, self.GAUGE_START, value_sweep, Theme.for_percent(pct), S(7))

        # 10% ごとの目盛り（0・50・100% は長く）。小さい文字盤は 0・50・100% だけ
        for i in range(11):
            major = i % 5 == 0
            if small and not major:
                continue
            a = math.radians(self.angle(i * 10))
            r1, r2 = r - S(15 if major else 11), r - S(6)
            pt.line(cx + math.cos(a) * r1, cy + math.sin(a) * r1, cx + math.cos(a) * r2, cy + math.sin(a) * r2,
                    Theme.TEXT if major else Theme.SUB, max(1, S(2)) if major else max(1, S(1)))

        # 針
        na = math.radians(self.angle(pct))
        nl = r - S(13)
        pt.line(cx, cy, cx + math.cos(na) * nl, cy + math.sin(na) * nl, Theme.TEXT if lit else Theme.SUB,
                max(1.5, S(2.5)), round_cap=True)
        hub = max(2, S(5))
        pt.ellipse(cx - hub, cy - hub, hub * 2, hub * 2, Theme.for_percent(pct) if lit else Theme.SUB)

        # 文字の位置（中心からの下方向）: 使用率, ラベル, 1行目, 2行目
        S = self.S
        o_pct, o_label, o_sub1, o_sub2 = (5, 22, 36, 49) if small else (12, 32, 50, 64)
        self.text("%d%%" % round(pct) if lit else "—", "pct", Theme.for_percent(pct) if lit else Theme.SUB,
                  cx, cy + S(o_pct), "n")
        self.text(label, "small" if small else "label", Theme.TEXT, cx, cy + S(o_label), "n")
        if win is None:
            return
        if not has:
            lines = ["データなし"]
        elif win.detail:
            lines = win.detail[:2]
        elif win.resets_at is not None:
            span = format_span(win.resets_at - dt.datetime.now())
            lines = [format_when_short(win.resets_at), span] if small else ["リセット " + format_when(win.resets_at), span]
        else:
            lines = ["未使用"]
        for i, line in enumerate(lines):
            self.text(line, "small", Theme.SUB, cx, cy + S(o_sub2 if i else o_sub1), "n")


def pump(seconds, dialog=None):
    """メッセージを処理しながら待つ（動作確認用）"""
    end = time.time() + seconds
    msg = wt.MSG()
    while time.time() < end:
        while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
            if dialog is not None and user32.IsDialogMessageW(dialog.hwnd, ctypes.byref(msg)):
                continue
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        time.sleep(0.01)


def main():
    # exe 版と同じ名前のミューテックスで、どちらか一方だけが動くようにする
    mutex = kernel32.CreateMutexW(None, True, "ClaudeMeter_SingleInstance")
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        return
    enable_dpi_awareness()
    enable_visual_styles()
    args = sys.argv[1:]

    if len(args) >= 2 and args[0] == "--snapshot-settings":
        # 設定画面を PNG に保存して終了する（動作確認用）
        # 3つ目・4つ目の引数で開く位置（モニター）を指定できる
        at = (int(args[2]), int(args[3])) if len(args) >= 4 else (0, 0)
        dlg = SettingsDialog(Settings.load(), False, at, lambda d: None)
        pump(0.8, dlg)
        capture_png(args[1], *window_rect(dlg.hwnd))
        return

    snapshot = args[1] if len(args) >= 2 and args[0] == "--snapshot" else None
    forced = float(args[2]) if snapshot and len(args) >= 3 else 0.0
    style = args[3] if snapshot and len(args) >= 4 else None
    MeterApp(snapshot, forced, style).run()
    del mutex


if __name__ == "__main__":
    try:
        main()
    except Exception:
        log_exception()
        raise
