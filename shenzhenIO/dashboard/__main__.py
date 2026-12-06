"""Serve the solver's SQLite history as a local browser dashboard."""

import argparse
from contextlib import closing
from datetime import datetime
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit

from storage.route_history import normalize_opening_board
from storage.timing_history import BUCKET_LABELS, EDGES_MS, HISTORY_PATH, MEASURED


DIRECTORY = Path(__file__).resolve().parent
HOST = "127.0.0.1"
DEFAULT_PORT = 8765
FIELDS = (
    "run_id", "deal", "ended_at", "outcome", "no_solution_reason", "opening_ms",
    "first_solution_ms", "elapsed_ms", "refinement_ms", "saved_moves", "peak_memory_bytes",
    "first_peak_memory_bytes", "refinement_peak_memory_bytes", "refinement_max_depth",
    "refinement_solutions", "refinement_hash_entries", "selected_steps", "retries",
    "opening_board", "opening_solution_json", "opening_solution_search",
)


def route_corpus(db):
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {"route_boards", "route_results"} <= tables:
        return {}
    rows = db.execute("""
        SELECT b.case_id, b.sources_json, MIN(r.steps) AS stored_steps,
               MIN(CASE WHEN r.status='optimal' THEN r.steps END) AS optimal_steps,
               MAX(CASE
                   WHEN r.status='optimal' THEN 4 WHEN r.status='no_solution' THEN 3
                   WHEN r.status='partial' AND COALESCE(json_extract(r.metrics_json, '$.termination'), '') != 'not_started' THEN 2
                   WHEN r.status='inconclusive' THEN 1 ELSE 0 END) AS search_state
        FROM route_boards b LEFT JOIN route_results r USING(case_id) GROUP BY b.case_id
    """)
    corpus = {}
    for row in rows:
        sources = json.loads(row["sources_json"])
        source = next((item for item in sources if item.get("active_history")), sources[0] if sources else {})
        case = {field: row[field] for field in ("case_id", "stored_steps", "optimal_steps", "search_state")}
        case["source"] = f"{source['run_id']} / {source['deal']}" if source else "—"
        corpus[case["case_id"]] = case
    return corpus


def merge_deal_routes(rows, corpus):
    for row in rows:
        board = row.pop("opening_board")
        path = row.pop("opening_solution_json")
        search = row.pop("opening_solution_search")
        row["case_id"] = None
        if board:
            try:
                normalized = normalize_opening_board(board)
                row["case_id"] = sha256(normalized.encode()).hexdigest()
            except ValueError:
                pass
        case_id = row["case_id"]
        row.update(stored_steps=None, optimal_steps=None, search_state=2 if row["refinement_ms"] is not None else 0)
        if case_id is None:
            continue
        case = corpus.setdefault(case_id, {"case_id": case_id, "stored_steps": None, "optimal_steps": None,
                                          "search_state": 0, "source": f"{row['run_id']} / {row['deal']}"})
        if path is not None:
            state = 2 if search == "unfinished" else 0
            steps = len(json.loads(path))
            if case["stored_steps"] is None or steps < case["stored_steps"]:
                case["stored_steps"] = steps
            if search == "exhausted":
                state = 4
                if case["optimal_steps"] is None or steps < case["optimal_steps"]:
                    case["optimal_steps"] = steps
            case["search_state"] = max(case["search_state"], state)
    for row in rows:
        if (case := corpus.get(row.pop("case_id"))) is not None:
            row.update(stored_steps=case["stored_steps"], optimal_steps=case["optimal_steps"],
                       search_state=max(row["search_state"], case["search_state"]))


def snapshot(database):
    with closing(sqlite3.connect(database.resolve(strict=True).as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        available = {row[1] for row in db.execute("PRAGMA table_info(deals)")}
        if not available:
            raise ValueError("数据库里没有 deals 表。")
        columns = ", ".join(field if field in available else f"NULL AS {field}" for field in FIELDS)
        rows = [dict(row) for row in db.execute(f"""
            SELECT *, CASE WHEN {MEASURED} THEN opening_ms END AS first_search_ms
            FROM (SELECT {columns} FROM deals) ORDER BY ended_at DESC, deal DESC
        """)]
        corpus = route_corpus(db)
        merge_deal_routes(rows, corpus)
    return {"rows": rows, "route_boards": list(corpus.values()), "edges": EDGES_MS, "buckets": BUCKET_LABELS,
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds")}


def render(database):
    data = snapshot(database)
    encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    template = (DIRECTORY / "template.html").read_text(encoding="utf-8")
    return template.replace("<!-- history snapshot -->", encoded), len(data["rows"])


def make_server(database, port=DEFAULT_PORT):
    class DashboardRequest(BaseHTTPRequestHandler):
        def do_GET(self):
            if urlsplit(self.path).path != "/":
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

    return ThreadingHTTPServer((HOST, port), DashboardRequest)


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
