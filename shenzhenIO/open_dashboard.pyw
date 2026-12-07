"""Start or reuse the local dashboard and open it in the default browser."""

import ctypes
import sys
from urllib.request import ProxyHandler, build_opener
import webbrowser

from dashboard.__main__ import DASHBOARD_ID_HEADER, HOST, LIVE_PORT, database_key, make_server
from storage.data_paths import HISTORY_PATH


def is_running(url, database):
    try:
        # Local service discovery must bypass system HTTP proxies.
        with build_opener(ProxyHandler({})).open(url + "health", timeout=2) as response:
            return response.status == 204 and response.headers.get(DASHBOARD_ID_HEADER) == database_key(database)
    except OSError:
        return False


def open_dashboard(database=HISTORY_PATH, port=LIVE_PORT):
    database = database.resolve(strict=True)
    url = f"http://{HOST}:{port}/"
    if is_running(url, database):
        webbrowser.open(url)
        return
    try:
        server = make_server(database, port)
    except OSError as bind_error:
        if not is_running(url, database):
            raise RuntimeError(f"无法在 {url} 启动看板。{bind_error}") from bind_error
        webbrowser.open(url)
        return

    with server:
        webbrowser.open(url)
        server.serve_forever()


if __name__ == "__main__":
    try:
        open_dashboard()
    except KeyboardInterrupt:
        pass
    except (OSError, RuntimeError) as error:
        if sys.stderr is None and sys.platform == "win32":
            ctypes.windll.user32.MessageBoxW(None, str(error), "深圳纸牌看板", 0x10)
        else:
            print(error, file=sys.stderr)
        raise SystemExit(1)
