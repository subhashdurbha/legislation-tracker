# Legislation Tracker

A command-line tool that compares two snapshots of bill data and reports what changed — new bills, status changes (e.g. "In Committee" → "Passed Senate"), and bills that dropped off the feed. Built to make it easier to monitor legislation on a specific topic without manually re-checking a legislature's website.

## Why I built this

While working in policy and campaign-adjacent roles, I found myself manually re-checking bill statuses to stay current for briefs and constituent outreach. This automates that check and produces a clean, shareable report of what actually changed.

## How it works

- Bill data is stored as JSON snapshots (`sample_data/`), each a dict of bills keyed by ID.
- `tracker.py` loads two snapshots, diffs them, and classifies each bill as `NEW`, `STATUS_CHANGE`, or `REMOVED_FROM_FEED`.
- Results print to the console and can optionally be exported to CSV.
- A `--topic` flag filters to a single policy area (e.g. `healthcare`, `immigration`, `housing`).

## Quick start

```bash
pip install -r requirements.txt   # only needed for live API mode
python tracker.py --demo
python tracker.py --demo --topic immigration
python tracker.py --demo --out report.csv
```

## Using real data

The demo runs entirely on bundled sample data — no API key required. To pull live bills:

1. Get a free API key from [api.congress.gov](https://api.congress.gov/sign-up/).
2. Set it as an environment variable: `export CONGRESS_API_KEY=your_key_here`
3. Implement the mapping in `fetch_live_bills()` in `tracker.py` to convert the API's response into the same `{bill_id: {...}}` shape used by `load_snapshot()`.
4. Save periodic snapshots (e.g. via a daily cron job) and diff them the same way as the sample data.

This same pattern works with other legislative APIs, like [OpenStates](https://docs.openstates.org/api-v3/) for state-level bills.

## Project structure

```
legislation-tracker/
├── tracker.py              # main script
├── sample_data/
│   ├── bills_snapshot_2026-07-01.json
│   └── bills_snapshot_2026-08-01.json
├── requirements.txt
└── README.md
```

## Possible extensions

- Email or Slack alerts when a tracked bill's status changes
- A small web dashboard instead of CLI output
- Multi-topic tracking with saved user preferences
