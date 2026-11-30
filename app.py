#!/usr/bin/env python3
"""
Legislation Tracker — web dashboard
------------------------------------
A small local web UI on top of tracker.py. Uses only the standard library.

Usage:
    python app.py              # http://127.0.0.1:8000
    python app.py --port 8080
"""

import argparse
import csv
import io
import json
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import live
from tracker import diff_snapshots, filter_by_topic

BASE_DIR = Path(__file__).resolve().parent
SNAPSHOT_DIR = BASE_DIR / "sample_data"
STATIC_DIR = BASE_DIR / "static"

CSV_FIELDS = ["bill_id", "number", "title", "change_type", "old_status",
              "new_status", "latest_action", "latest_action_date"]


def list_snapshots():
    return sorted(p.name for p in SNAPSHOT_DIR.glob("*.json"))


def read_snapshot(name):
    """Load a snapshot by file name, restricted to SNAPSHOT_DIR."""
    if name not in list_snapshots():
        raise ValueError(f"Unknown snapshot: {name}")
    with open(SNAPSHOT_DIR / name, "r", encoding="utf-8") as f:
        return json.load(f)


def index_bills(bills):
    if not isinstance(bills, list):
        raise ValueError("Snapshot must be a JSON array of bills")
    out = {}
    for b in bills:
        if not isinstance(b, dict) or "bill_id" not in b:
            raise ValueError("Every bill needs a bill_id")
        out[b["bill_id"]] = b
    return out


def build_report(old_list, new_list, topic=None):
    old_all, new_all = index_bills(old_list), index_bills(new_list)
    topics = sorted({b.get("topic", "") for b in [*old_all.values(), *new_all.values()]} - {""})

    old_bills = filter_by_topic(old_all, topic)
    new_bills = filter_by_topic(new_all, topic)
    changes = diff_snapshots(old_bills, new_bills)

    # Enrich change records with bill metadata for display.
    for c in changes:
        src = new_bills.get(c["bill_id"]) or old_bills.get(c["bill_id"]) or {}
        for key in ("chamber", "topic", "sponsor", "introduced_date"):
            c[key] = src.get(key)

    return {
        "topic": topic,
        "topics": topics,
        "changes": changes,
        "bills": sorted(new_bills.values(), key=lambda b: b.get("latest_action_date") or "", reverse=True),
        "counts": {
            "old": len(old_bills),
            "new": len(new_bills),
            "status_change": sum(c["change_type"] == "STATUS_CHANGE" for c in changes),
            "added": sum(c["change_type"] == "NEW" for c in changes),
            "removed": sum(c["change_type"] == "REMOVED_FROM_FEED" for c in changes),
        },
    }


def to_csv(changes):
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_FIELDS, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(changes)
    return buf.getvalue()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # quieter console
        pass

    def _send(self, status, body, content_type="application/json", headers=None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj, status=200):
        self._send(status, json.dumps(obj))

    def do_GET(self):
        url = urlparse(self.path)
        qs = {k: v[0] for k, v in parse_qs(url.query).items()}
        try:
            if url.path in ("/", "/index.html"):
                self._send(200, (STATIC_DIR / "index.html").read_bytes(), "text/html; charset=utf-8")
            elif url.path == "/api/meta":
                self._json({"states": live.STATES, "topics": list(live.TOPICS), **live.settings_status()})
            elif url.path == "/api/live":
                self._json(live.fetch_live(qs.get("level"), qs.get("from"), qs.get("to"),
                                           state=qs.get("state"), keyword=qs.get("q")))
            elif url.path == "/api/live/history":
                self._json(live.fetch_federal_history(qs.get("congress"), qs.get("type", ""), qs.get("number"),
                                                      qs.get("from", ""), qs.get("to", "")))
            elif url.path == "/api/snapshots":
                self._json({"snapshots": list_snapshots()})
            elif url.path in ("/api/diff", "/api/export.csv"):
                report = build_report(read_snapshot(qs["old"]), read_snapshot(qs["new"]), qs.get("topic") or None)
                if url.path == "/api/diff":
                    self._json(report)
                else:
                    self._send(200, to_csv(report["changes"]), "text/csv; charset=utf-8",
                               {"Content-Disposition": 'attachment; filename="legislation_report.csv"'})
            else:
                self._json({"error": "Not found"}, 404)
        except live.APIError as e:
            self._json({"error": str(e)}, e.status)
        except (KeyError, ValueError) as e:
            self._json({"error": str(e)}, 400)

    def _save_settings(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(min(length, 10000)) or b"{}")
            self._json(_save_settings_impl(body))
        except (ValueError, TypeError) as e:
            self._json({"error": str(e)}, 400)

    def _same_origin(self):
        """Block cross-site POSTs (e.g. a web page trying to overwrite saved API keys)."""
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).netloc != self.headers.get("Host"):
            return False
        return (self.headers.get("Content-Type") or "").startswith("application/json")

    def do_POST(self):
        """Diff two uploaded snapshots: body = {"old": [...], "new": [...], "topic": str|null}."""
        url = urlparse(self.path)
        if not self._same_origin():
            return self._json({"error": "Forbidden"}, 403)
        if url.path == "/api/settings":
            return self._save_settings()
        if url.path not in ("/api/diff", "/api/export.csv"):
            return self._json({"error": "Not found"}, 404)
        try:
            length = int(self.headers.get("Content-Length", 0))
            if length > 20 * 1024 * 1024:
                raise ValueError("Upload too large")
            body = json.loads(self.rfile.read(length) or b"{}")
            report = build_report(body["old"], body["new"], body.get("topic") or None)
            if url.path == "/api/diff":
                self._json(report)
            else:
                self._send(200, to_csv(report["changes"]), "text/csv; charset=utf-8",
                           {"Content-Disposition": 'attachment; filename="legislation_report.csv"'})
        except (KeyError, ValueError, TypeError) as e:
            self._json({"error": f"Invalid snapshot data: {e}"}, 400)


def _save_settings_impl(body):
    results, updates = {}, {}
    for field, env_name, kind in (("congress_key", "CONGRESS_API_KEY", "congress"),
                                  ("openstates_key", "OPENSTATES_API_KEY", "openstates")):
        if field not in body:
            continue
        value = (body[field] or "").strip()
        if value and not value.replace("-", "").replace("_", "").isalnum():
            results[field] = {"ok": False, "message": "That doesn't look like an API key."}
            continue
        if value:
            ok, msg = live.validate_key(kind, value)
            results[field] = {"ok": ok, "message": msg}
            if not ok:
                continue
        else:
            results[field] = {"ok": True, "message": "Key removed."}
        updates[env_name] = value
    if updates:
        live.save_keys(updates)
    return {"results": results, **live.settings_status()}


def main():
    parser = argparse.ArgumentParser(description="Run the Legislation Tracker web dashboard.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--no-browser", action="store_true", help="Don't open a browser tab")
    args = parser.parse_args()

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    url = f"http://{args.host}:{args.port}"
    print(f"Legislation Tracker running at {url}  (Ctrl+C to stop)")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
