"""Submit every paper in papers.json to a running backend and wait for each to finish.

Usage: python scripts/batch_papers.py [--api URL] [--concurrency N] [--team NAME]
Logs in with PAPERSTEIN_USER / PAPERSTEIN_PASSWORD (default: the seeded alice user).
Writes one line per project to scripts/batch_results.jsonl. Papers whose project is running,
completed, or was rejected are skipped. Needs Python 3.10+ (e.g. backend/.venv/bin/python).
"""

import argparse
import json
import os
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).parent


def call(api: str, method: str, path: str, token: str | None = None, body: dict | None = None):
    req = urllib.request.Request(
        f"{api}{path}",
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"}
        | ({"Authorization": f"Bearer {token}"} if token else {}),
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        raw = resp.read()
    return json.loads(raw) if raw else None


def run_one(api: str, token: str, team_id: str, paper: dict) -> dict:
    # Touch scripts/PAUSE to hold the next submission (e.g. to restart the backend).
    while (HERE / "PAUSE").exists():
        time.sleep(15)
    created = call(api, "POST", f"/api/teams/{team_id}/projects", token, paper)
    pid = created["id"]
    started = time.time()
    while True:
        time.sleep(30)
        project = call(api, "GET", f"/api/projects/{pid}", token)
        if project["status"] in ("completed", "failed", "rejected"):
            break
        if time.time() - started > 3 * 3600:
            project["status"] = "timeout"
            break
    if project["status"] == "completed":
        call(api, "PATCH", f"/api/projects/{pid}", token, {"visibility": "public"})
    row = {
        "name": paper["name"],
        "id": pid,
        "status": project["status"],
        "minutes": round((time.time() - started) / 60, 1),
        "error": project.get("error_message") or project.get("rejection_reason"),
    }
    with (HERE / "batch_results.jsonl").open("a") as out:
        out.write(json.dumps(row) + "\n")
    print(row, flush=True)
    return row


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", default="http://localhost:8001")
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--team", default="Vision Lab")
    parser.add_argument("--only", default="", help="substring filter on the paper name")
    args = parser.parse_args()
    token = call(
        args.api,
        "POST",
        "/api/sessions",
        body={
            "username": os.environ.get("PAPERSTEIN_USER", "alice"),
            "password": os.environ.get("PAPERSTEIN_PASSWORD", "paperstein"),
        },
    )["access_token"]
    teams = call(args.api, "GET", "/api/me/teams", token)
    team_id = next(t["team_id"] for t in teams if t["team_name"] == args.team)
    # Skip papers that finished well or are still in flight, so a rerun picks up where it stopped.
    done = {
        p["name"]
        for p in call(args.api, "GET", "/api/me/projects", token)
        if p["status"] in ("completed", "rejected", "running", "submitted")
    }
    papers = [
        p
        for p in json.loads((HERE / "papers.json").read_text())
        if args.only in p["name"] and p["name"] not in done
    ]
    with ThreadPoolExecutor(args.concurrency) as pool:
        list(pool.map(lambda p: run_one(args.api, token, team_id, p), papers))


if __name__ == "__main__":
    main()
