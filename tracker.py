#!/usr/bin/env python3
"""
Legislation Tracker
--------------------
Tracks the status of bills over time and reports what changed between
two snapshots. Ships with sample data so it runs out of the box; point
it at a real API (e.g. Congress.gov) by implementing fetch_live_bills().

Usage:
    python tracker.py --demo
    python tracker.py --demo --topic healthcare
    python tracker.py --old sample_data/bills_snapshot_2026-07-01.json \
                       --new sample_data/bills_snapshot_2026-08-01.json \
                       --topic immigration --out report.csv
"""

import argparse
import csv
import json
import os
import sys
from pathlib import Path

try:
    import requests  # only needed for live API mode
except ImportError:
    requests = None

BASE_DIR = Path(__file__).resolve().parent
DEMO_OLD = BASE_DIR / "sample_data" / "bills_snapshot_2026-07-01.json"
DEMO_NEW = BASE_DIR / "sample_data" / "bills_snapshot_2026-08-01.json"


def load_snapshot(path):
    with open(path, "r", encoding="utf-8") as f:
        bills = json.load(f)
    return {b["bill_id"]: b for b in bills}


def fetch_live_bills(api_key, congress=119, topic=None):
    """
    Placeholder for a real Congress.gov (or OpenStates) API call.
    Requires a free API key: https://api.congress.gov/sign-up/

    Not called in demo mode. Wire this up and swap it in for
    load_snapshot() once you have a key and want live data.
    """
    if requests is None:
        raise RuntimeError("Install requests: pip install requests")

    url = f"https://api.congress.gov/v3/bill/{congress}"
    params = {"api_key": api_key, "format": "json", "limit": 250}
    resp = requests.get(url, params=params, timeout=15)
    resp.raise_for_status()
    data = resp.json()
    # Real usage would map the API's response shape into the same
    # dict-of-bill-id structure used by load_snapshot() above.
    return data


def filter_by_topic(bills, topic):
    if not topic:
        return bills
    topic = topic.lower()
    return {bid: b for bid, b in bills.items() if b.get("topic", "").lower() == topic}


def diff_snapshots(old_bills, new_bills):
    """Return a list of change records: new bills, status changes, and removed bills."""
    changes = []

    for bid, new in new_bills.items():
        old = old_bills.get(bid)
        if old is None:
            changes.append({
                "bill_id": bid,
                "number": new["number"],
                "title": new["title"],
                "change_type": "NEW",
                "old_status": None,
                "new_status": new["status"],
                "latest_action": new["latest_action"],
                "latest_action_date": new["latest_action_date"],
            })
        elif old["status"] != new["status"]:
            changes.append({
                "bill_id": bid,
                "number": new["number"],
                "title": new["title"],
                "change_type": "STATUS_CHANGE",
                "old_status": old["status"],
                "new_status": new["status"],
                "latest_action": new["latest_action"],
                "latest_action_date": new["latest_action_date"],
            })

    for bid, old in old_bills.items():
        if bid not in new_bills:
            changes.append({
                "bill_id": bid,
                "number": old["number"],
                "title": old["title"],
                "change_type": "REMOVED_FROM_FEED",
                "old_status": old["status"],
                "new_status": None,
                "latest_action": old["latest_action"],
                "latest_action_date": old["latest_action_date"],
            })

    changes.sort(key=lambda c: c["latest_action_date"] or "", reverse=True)
    return changes


def print_report(changes, topic=None):
    header = f"Legislation changes{f' ({topic})' if topic else ''}"
    print(header)
    print("=" * len(header))
    if not changes:
        print("No changes detected between snapshots.")
        return

    for c in changes:
        if c["change_type"] == "NEW":
            print(f"[NEW]      {c['number']}: {c['title']}")
            print(f"           Status: {c['new_status']}  ({c['latest_action_date']})")
        elif c["change_type"] == "STATUS_CHANGE":
            print(f"[UPDATED]  {c['number']}: {c['title']}")
            print(f"           {c['old_status']}  -->  {c['new_status']}  ({c['latest_action_date']})")
        else:
            print(f"[DROPPED]  {c['number']}: {c['title']} (last seen: {c['old_status']})")
        print(f"           Latest action: {c['latest_action']}")
        print()


def write_csv(changes, out_path):
    fieldnames = ["bill_id", "number", "title", "change_type", "old_status",
                  "new_status", "latest_action", "latest_action_date"]
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(changes)
    print(f"Wrote {len(changes)} rows to {out_path}")


def main():
    parser = argparse.ArgumentParser(description="Track legislation status changes between two snapshots.")
    parser.add_argument("--demo", action="store_true", help="Use bundled sample data")
    parser.add_argument("--old", type=str, help="Path to older snapshot JSON")
    parser.add_argument("--new", type=str, help="Path to newer snapshot JSON")
    parser.add_argument("--topic", type=str, default=None,
                         help="Filter to a topic, e.g. healthcare, immigration, housing, education, civil rights")
    parser.add_argument("--out", type=str, default=None, help="Write results to this CSV path")
    args = parser.parse_args()

    if args.demo:
        old_path, new_path = DEMO_OLD, DEMO_NEW
    elif args.old and args.new:
        old_path, new_path = args.old, args.new
    else:
        print("Provide --demo, or both --old and --new snapshot paths.", file=sys.stderr)
        sys.exit(1)

    old_bills = load_snapshot(old_path)
    new_bills = load_snapshot(new_path)

    if args.topic:
        old_bills = filter_by_topic(old_bills, args.topic)
        new_bills = filter_by_topic(new_bills, args.topic)

    changes = diff_snapshots(old_bills, new_bills)
    print_report(changes, topic=args.topic)

    if args.out:
        write_csv(changes, args.out)


if __name__ == "__main__":
    main()
