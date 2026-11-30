# Legislation Tracker

Track what's moving in Congress and all 50 state legislatures: what became law, what advanced, and what was newly introduced in any timeframe, filtered by topic. Includes a local web dashboard with live data and a command-line tool that compares two snapshots of bill data. Built to make it easier to monitor legislation on a specific topic without manually re-checking a legislature's website.

![Dashboard showing federal bills that became law in the last 30 days](docs/screenshot-became-law.png)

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

## Web dashboard

```bash
python3 app.py            # opens http://127.0.0.1:8000
```

A local web UI (standard library only, no extra installs) with two modes:

**Live legislation** (default): no data files needed.
- Choose **Federal** or any **state** (plus DC and Puerto Rico) and a timeframe: last 7/30/90 days, year to date, or a custom range
- See what became law, what advanced (changed status), what was newly introduced, and all other activity in that window
- Filter by topic (matched from bill titles), search by keyword, hide resolutions
- Expand any bill to see its actions in that period; link out to Congress.gov / OpenStates
- Export CSV or copy a plain-text summary for briefs and outreach

**Compare snapshots**: the original snapshot diff, for the files in `sample_data/` or two of your own.

Every view has a shareable URL, for example `?level=state&state=NJ&range=90d&topic=housing&view=advanced`.

<table>
  <tr>
    <td><img src="docs/screenshot-live.png" alt="Live view: all federal bill activity in the last 30 days, with topic counts"></td>
    <td><img src="docs/screenshot-snapshots.png" alt="Snapshot comparison showing status changes between two dates"></td>
  </tr>
  <tr>
    <td align="center"><sub>All activity, filterable by topic and keyword</sub></td>
    <td align="center"><sub>Compare two snapshots</sub></td>
  </tr>
</table>

### API keys (free)

| Source | Needed for | Without a key |
| --- | --- | --- |
| [Congress.gov](https://api.congress.gov/sign-up/) | Federal bills | Works on a shared demo key, limited to ~10 requests/hour |
| [OpenStates](https://openstates.org/accounts/signup/) | State bills | Required |

Paste keys into the dashboard's **Settings** (gear icon). They're checked, then saved to `.env` in this folder (git-ignored). You can also set `CONGRESS_API_KEY` / `OPENSTATES_API_KEY` as environment variables. API responses are cached in `.cache/` for an hour to stay within rate limits.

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
├── tracker.py              # main script (CLI + diff logic)
├── app.py                  # web dashboard server
├── live.py                 # Congress.gov + OpenStates fetching and status logic
├── static/
│   └── index.html          # dashboard UI
├── docs/                   # README screenshots
├── sample_data/
│   ├── bills_snapshot_2026-07-01.json
│   └── bills_snapshot_2026-08-01.json
├── requirements.txt
└── README.md
```

## Possible extensions

- Email or Slack alerts when a tracked bill's status changes
- Multi-topic tracking with saved user preferences
