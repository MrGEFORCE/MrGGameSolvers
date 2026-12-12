"""Serve the solver's SQLite history as a local browser dashboard."""

import argparse
from contextlib import closing
from datetime import datetime
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
import sqlite3
import sys
from urllib.parse import urlsplit

from storage.route_history import normalize_opening_board
from storage.timing_history import BUCKET_LABELS, EDGES_MS, HISTORY_PATH, MEASURED


DIRECTORY = Path(__file__).resolve().parent
HOST = "127.0.0.1"
DEFAULT_PORT = 8765
LIVE_PORT = 8766
DASHBOARD_ID_HEADER = "X-Shenzhen-Dashboard"
DASHBOARD_BACKEND = "cuda_hybrid"
DASHBOARD_MEMORY_PRESET = "perf"
FIELDS = (
    "run_id", "deal", "ended_at", "outcome", "no_solution_reason", "opening_ms",
    "first_solution_ms", "elapsed_ms", "wall_ms", "refinement_ms", "saved_moves", "peak_memory_bytes",
    "first_peak_memory_bytes", "refinement_peak_memory_bytes", "refinement_max_depth",
    "refinement_solutions", "refinement_hash_entries", "selected_steps", "retries",
    "opening_board", "opening_solution_json", "opening_solution_search", "opening_optimal_found",
    "solver_backend", "solver_memory_preset", "used_gpu",
)


def opening_routes(rows):
    for row in rows:
        board = row.pop("opening_board")
        path = row.pop("opening_solution_json")
        search = row.pop("opening_solution_search")
        case_id = None
        if board:
            try:
                case_id = sha256(normalize_opening_board(board).encode()).hexdigest()
            except ValueError:
                pass
        steps = len(json.loads(path)) if path is not None else None
        proved = steps is not None and (row["opening_optimal_found"] == 1 or
                                         (row["opening_optimal_found"] is None and search == "exhausted"))
        state = 4 if proved else 2 if search == "unfinished" or row["refinement_ms"] is not None else 0
        if row["outcome"] == "no_solution" and row["no_solution_reason"] in (None, "exhausted") and steps is None:
            state = 3
        row.update(case_id=case_id, stored_steps=steps, optimal_steps=steps if proved else None, search_state=state)


def snapshot(database):
    with closing(sqlite3.connect(database.resolve(strict=True).as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        available = {row[1] for row in db.execute("PRAGMA table_info(deals)")}
        if not available:
            raise ValueError("数据库里没有 deals 表。")
        columns = ", ".join(field if field in available else f"NULL AS {field}" for field in FIELDS)
        total_deals = db.execute("SELECT COUNT(*) FROM deals").fetchone()[0]
        rows = [dict(row) for row in db.execute(f"""
            SELECT *, CASE WHEN {MEASURED} THEN opening_ms END AS first_search_ms
            FROM (SELECT {columns} FROM deals)
            WHERE solver_backend = ? AND solver_memory_preset = ?
            ORDER BY ended_at DESC, deal DESC
        """, (DASHBOARD_BACKEND, DASHBOARD_MEMORY_PRESET))]
        opening_routes(rows)
    return {
        "rows": rows,
        "edges": EDGES_MS,
        "buckets": BUCKET_LABELS,
        "scope": {
            "solver_backend": DASHBOARD_BACKEND,
            "solver_memory_preset": DASHBOARD_MEMORY_PRESET,
            "label": "CUDA 混合 + 高性能版",
            "total_deals": total_deals,
            "included_deals": len(rows),
            "excluded_deals": total_deals - len(rows),
        },
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }


def render(database):
    data = snapshot(database)
    encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    template = (DIRECTORY / "template.html").read_text(encoding="utf-8")
    return template.replace("<!-- history snapshot -->", encoded), len(data["rows"])


def database_key(database):
    return sha256(database.resolve().as_uri().encode()).hexdigest()


class LocalDashboardServer(ThreadingHTTPServer):
    allow_reuse_address = not hasattr(socket, "SO_EXCLUSIVEADDRUSE")

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def make_server(database, port=DEFAULT_PORT):
    key = database_key(database)

    class DashboardRequest(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            if sys.stderr is not None:
                super().log_message(format, *args)

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/health":
                self.send_response(204)
                self.send_header(DASHBOARD_ID_HEADER, key)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
            if path != "/":
                self.send_error(404)
                return
            try:
                html, _ = render(database)
                status, content_type = 200, "text/html"
            except (OSError, sqlite3.Error, ValueError) as error:
                html = f"暂时无法读取统计数据库。{error}"
                status, content_type = 503, "text/plain"
            body = html.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return LocalDashboardServer((HOST, port), DashboardRequest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=HISTORY_PATH)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--output", type=Path, help="导出一次静态快照，供离线查看。")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("端口必须为 1 至 65535。")
    if args.output and args.db.resolve() == args.output.resolve():
        parser.error("输出文件和数据库必须使用不同路径。")
    if args.output and args.output.resolve() == DIRECTORY / "report.html":
        parser.error("report.html 是实时入口，请将离线快照导出到其他文件，例如 dashboard/snapshot.html。")
    try:
        if args.output:
            html, count = render(args.db)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(html, encoding="utf-8")
            print(f"{count} 局 → {args.output.resolve()}")
        else:
            with make_server(args.db, args.port) as server:
                print(f"http://{HOST}:{server.server_port}/", flush=True)
                server.serve_forever()
    except (OSError, sqlite3.Error, ValueError) as error:
        parser.exit(1, f"看板启动或导出失败。{error}\n")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
