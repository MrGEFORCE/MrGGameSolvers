"""本机 Tametsi 安装目录发现、额外关卡目录与游戏自带 JDK 定位。

阶段 9 的连接流程不再要求用户先选 ``.puz``：默认按运行中的 Tametsi 进程找到游戏目录，
再读取安装目录下的 ``puzzles/*.puz`` 作为额外关卡目录。这里只做只读查询：

- 进程镜像路径（``QueryFullProcessImageNameW``）给出正在运行的那份安装；
- 环境变量 ``TAMETSI_HOME`` 可显式覆盖；
- 上次成功发现的目录缓存在 ``.local-data/install.json``，游戏没运行时也能继续用；
- 以上都没有时，按注册表里的 Steam 库目录找 ``steamapps/common/Tametsi``。

额外关卡的标题与 ID 从 ``.puz`` 解析，读取结果按文件修改时间缓存；游戏目录只读，
不写入任何文件。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from ..pos_det import Puzzle, PuzParseError, load_puzzle

LOCAL_DATA = Path(__file__).resolve().parent / ".local-data"
DEFAULT_INSTALL_CACHE = LOCAL_DATA / "install.json"
DEFAULT_PUZZLE_CACHE = LOCAL_DATA / "extra_puzzles.json"
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


class InstallError(RuntimeError):
    """显式指定的游戏目录不可用。"""


@dataclass(frozen=True)
class ExtraPuzzle:
    """安装目录里的一份额外关卡。"""

    id: str
    title: str
    path: str

    def to_json(self) -> dict:
        return {"id": self.id, "title": self.title, "path": self.path}


def process_image_path(pid: int) -> Path | None:
    """按 PID 取可执行文件路径；权限不足或进程已退出时返回 ``None``。"""
    if sys.platform != "win32":
        return None
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return None
    try:
        capacity = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(capacity.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(capacity)):
            return None
        return Path(buffer.value)
    finally:
        kernel32.CloseHandle(handle)


def is_tametsi_process(pid: int) -> bool:
    path = process_image_path(pid)
    return path is not None and path.name.lower() == "tametsi.exe"


def tametsi_windows() -> list:
    """枚举 Tametsi 进程的可见顶层窗口；优先标题正好是 ``Tametsi`` 的棋盘窗口。

    游戏安装目录里还带 Java 小工具（例如 ``Tametsi .puz Parser & Geometry Module``），
    它们也是 ``tametsi.exe`` 进程。日常连接只应看到棋盘窗口，所以标题精确匹配优先；
    没有精确匹配时再退回进程名 / 标题子串，确实有多个棋盘窗口才让用户选。
    """
    from .window import list_windows

    windows = list(list_windows())
    by_process = [info for info in windows if is_tametsi_process(info.pid)]
    pool = by_process or [info for info in windows if "tametsi" in info.title.lower()]
    exact = [info for info in pool if info.title.strip().lower() == "tametsi"]
    return exact or pool


def _looks_like_game(directory: Path) -> bool:
    return (directory / "tametsi.exe").is_file() and (directory / "puzzles").is_dir()


def _read_install_cache(path: Path) -> Path | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = data.get("game_dir")
    if not value:
        return None
    candidate = Path(value)
    return candidate if _looks_like_game(candidate) else None


def _write_install_cache(directory: Path, path: Path) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"game_dir": str(directory), "updated": time.time()}, ensure_ascii=False),
            encoding="utf-8",
        )
    except OSError:
        pass


def _steam_candidates() -> list[Path]:
    """按 Steam 注册表与库目录列出候选安装路径（只读）。"""
    if sys.platform != "win32":
        return []
    try:
        import winreg
    except ImportError:  # pragma: no cover - 非 Windows
        return []
    roots: list[Path] = []
    for hive, key_name in (
        (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam"),
    ):
        try:
            with winreg.OpenKey(hive, key_name) as key:
                value, _kind = winreg.QueryValueEx(key, "SteamPath")
                roots.append(Path(value))
        except OSError:
            continue
    libraries: list[Path] = []
    for root in roots:
        libraries.append(root)
        vdf = root / "steamapps" / "libraryfolders.vdf"
        if not vdf.is_file():
            continue
        try:
            text = vdf.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for match in re.finditer(r'"path"\s+"([^"]+)"', text):
            libraries.append(Path(match.group(1)))
    return [library / "steamapps" / "common" / "Tametsi" for library in libraries]


def find_game_dir(
    *,
    explicit: str | Path | None = None,
    pid: int | None = None,
    install_cache: str | Path | None = None,
    use_cache: bool = True,
) -> Path | None:
    """按显式目录 → 运行进程 → 环境变量 → 缓存 → Steam 库的顺序找游戏目录。"""
    if explicit is not None:
        candidate = Path(explicit)
        if not _looks_like_game(candidate):
            raise InstallError(f"{candidate} 下没有 tametsi.exe 或 puzzles 目录")
        return candidate
    if pid is not None:
        image = process_image_path(pid)
        if image is not None:
            candidate = image.parent
            if _looks_like_game(candidate):
                _write_install_cache(
                    candidate,
                    Path(install_cache) if install_cache is not None else DEFAULT_INSTALL_CACHE,
                )
                return candidate
    env = os.environ.get("TAMETSI_HOME")
    if env:
        candidate = Path(env)
        if _looks_like_game(candidate):
            return candidate
    if use_cache:
        cached = _read_install_cache(
            Path(install_cache) if install_cache is not None else DEFAULT_INSTALL_CACHE
        )
        if cached is not None:
            return cached
    for candidate in _steam_candidates():
        if _looks_like_game(candidate):
            _write_install_cache(
                candidate,
                Path(install_cache) if install_cache is not None else DEFAULT_INSTALL_CACHE,
            )
            return candidate
    return None


def game_font(directory: str | Path | None) -> Path | None:
    """游戏自带 JDK 里的 DejaVuSans（标题文字的渲染字体）。"""
    if directory is None:
        return None
    base = Path(directory) / "jre"
    for candidate in (
        base / "jre" / "lib" / "fonts" / "DejaVuSans.ttf",
        base / "lib" / "fonts" / "DejaVuSans.ttf",
    ):
        if candidate.is_file():
            return candidate
    return None


def game_jdk(directory: str | Path | None) -> tuple[Path | None, Path | None]:
    """返回游戏自带的 ``(javac, java)``；缺失的项为 ``None``。"""
    if directory is None:
        return None, None
    base = Path(directory) / "jre" / "bin"
    javac = base / "javac.exe"
    java = base / "java.exe"
    return (javac if javac.is_file() else None, java if java.is_file() else None)


def declared_canvas(directory: str | Path | None) -> tuple[int, int] | None:
    """游戏 ``config.txt`` 里声明的窗口尺寸（``w=`` / ``h=``）。

    阶段 13 实测：Tametsi 只按这个尺寸绘制画布，窗口放大不会缩放画面。绑定与抓帧
    都按这个尺寸取画布子矩形；读不到配置时返回 ``None``，由调用方退回整块客户区。
    """
    if directory is None:
        return None
    path = Path(directory) / "config.txt"
    if not path.is_file():
        return None
    values: dict[str, int] = {}
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        key, _, raw = line.partition("=")
        key = key.strip().lower()
        if key not in ("w", "h"):
            continue
        try:
            values[key] = int(float(raw.strip()))
        except ValueError:
            continue
    width, height = values.get("w"), values.get("h")
    if not width or not height or width <= 0 or height <= 0:
        return None
    return (width, height)


def column_countdown(directory: str | Path | None = None) -> bool:
    """``config.txt`` 里的「列倒计数」开关。

    关闭时线索行显示的是绝对雷数；打开时显示剩余数（要加回覆盖范围内的可见旗才能
    与布局公开值比较）。读不到配置时按游戏默认（关闭）处理。
    """
    if directory is None:
        try:
            directory = find_game_dir()
        except Exception:  # noqa: BLE001 - 找不到安装就退回默认值
            return False
    path = Path(directory) / "config.txt"
    if not path.is_file():
        return False
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        key, _, raw = line.partition("=")
        if key.strip().lower() != "column countdown":
            continue
        return raw.strip().lower() in ("true", "1", "yes", "on")
    return False


def _read_puzzle_cache(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    puzzles = data.get("puzzles")
    return puzzles if isinstance(puzzles, dict) else {}


def _write_puzzle_cache(path: Path, game_dir: Path, puzzles: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {"game_dir": str(game_dir), "puzzles": puzzles, "updated": time.time()},
                ensure_ascii=False,
                indent=1,
            ),
            encoding="utf-8",
        )
    except OSError:
        pass


def list_extra_puzzles(
    game_dir: str | Path | None,
    *,
    cache_path: str | Path | None = None,
    use_cache: bool = True,
) -> list[ExtraPuzzle]:
    """读取 ``<游戏目录>/puzzles/*.puz`` 的 ID 与标题；按 mtime 增量缓存。"""
    if game_dir is None:
        return []
    directory = Path(game_dir)
    puzzles_dir = directory / "puzzles"
    if not puzzles_dir.is_dir():
        return []
    cache_file = Path(cache_path) if cache_path is not None else DEFAULT_PUZZLE_CACHE
    cached = _read_puzzle_cache(cache_file) if use_cache else {}
    result: list[ExtraPuzzle] = []
    changed = False
    seen: set[str] = set()
    for path in sorted(puzzles_dir.glob("*.puz")):
        name = path.name
        seen.add(name)
        stat = path.stat()
        entry = cached.get(name)
        if (
            not isinstance(entry, dict)
            or entry.get("mtime") != stat.st_mtime
            or entry.get("size") != stat.st_size
        ):
            try:
                puzzle: Puzzle = load_puzzle(path)
            except (PuzParseError, OSError, ValueError):
                entry = {
                    "mtime": stat.st_mtime,
                    "size": stat.st_size,
                    "id": path.stem,
                    "title": path.stem,
                    "error": True,
                }
            else:
                entry = {
                    "mtime": stat.st_mtime,
                    "size": stat.st_size,
                    "id": puzzle.id,
                    "title": puzzle.title or puzzle.id,
                }
            cached[name] = entry
            changed = True
        result.append(
            ExtraPuzzle(
                id=str(entry.get("id") or path.stem),
                title=str(entry.get("title") or path.stem),
                path=str(path),
            )
        )
    for name in list(cached):
        if name not in seen:
            cached.pop(name)
            changed = True
    if changed:
        _write_puzzle_cache(cache_file, directory, cached)
    return result


__all__ = [
    "DEFAULT_INSTALL_CACHE",
    "DEFAULT_PUZZLE_CACHE",
    "ExtraPuzzle",
    "InstallError",
    "find_game_dir",
    "game_font",
    "game_jdk",
    "is_tametsi_process",
    "list_extra_puzzles",
    "process_image_path",
    "tametsi_windows",
]
