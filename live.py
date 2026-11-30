"""
Live legislation data
---------------------
Fetches bills with activity in a date window from:
  * Congress.gov API  (federal)  - https://api.congress.gov/sign-up/
  * OpenStates API v3 (states)   - https://openstates.org/accounts/signup/

Every bill is normalized into one record shape so the UI doesn't care
about the source. Responses are cached on disk to stay within API rate
limits. Standard library only.
"""

import hashlib
import json
import os
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
CACHE_DIR = BASE_DIR / ".cache"
ENV_PATH = BASE_DIR / ".env"

CONGRESS_API = "https://api.congress.gov/v3"
OPENSTATES_API = "https://v3.openstates.org"
DEMO_KEY = "DEMO_KEY"  # api.data.gov shared key: works, but ~10 requests/hour

LIST_TTL = 60 * 60          # 1 hour
DETAIL_TTL = 6 * 60 * 60    # 6 hours

STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
    "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia",
    "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois",
    "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
    "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
    "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon",
    "PA": "Pennsylvania", "PR": "Puerto Rico", "RI": "Rhode Island", "SC": "South Carolina",
    "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont",
    "VA": "Virginia", "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
}

# Topic presets, matched against bill titles (and state subject tags).
TOPICS = {
    "healthcare": ["health", "medicare", "medicaid", "hospital", "drug", "pharma", "insurance",
                   "mental", "patient", "physician", "nurse", "opioid", "vaccine", "disease", "medical"],
    "immigration": ["immigra", "alien", "visa", "asylum", "border", "citizenship", "refugee",
                    "deport", "naturaliz", "migrant"],
    "housing": ["housing", "rent", "tenant", "landlord", "mortgage", "homeless", "home buyer",
                "homebuyer", "eviction", "dwelling", "zoning"],
    "education": ["education", "school", "student", "teacher", "college", "universit", "tuition",
                  "higher ed", "child care", "childcare", "literacy", "pell"],
    "civil rights": ["civil right", "voting", "voter", "discriminat", "equal", "equity", "disabilit",
                     "lgbt", "gender", "racial", "hate crime", "civil libert", "privacy"],
    "environment": ["environment", "climate", "energy", "emission", "pollution", "water", "conservation",
                    "wildlife", "renewable", "clean air", "forest", "wildfire", "epa"],
    "criminal justice": ["crime", "criminal", "police", "law enforcement", "prison", "sentenc", "firearm",
                         "gun", "justice", "incarcerat", "fentanyl", "court"],
    "economy & taxes": ["tax", "budget", "appropriation", "tariff", "trade", "small business", "economic",
                        "financial", "bank", "debt", "spending", "revenue"],
    "labor": ["labor", "worker", "employ", "wage", "union", "workforce", "leave", "pension", "retire"],
    "veterans & defense": ["veteran", "defense", "military", "armed forces", "national guard", "servicemember"],
}

# Rank used to decide whether an action advances a bill's status.
RANK = {"Introduced": 0, "In Committee": 1, "Reported by Committee": 2, "Pending Floor Vote": 2,
        "Passed": 3, "Passed Both Chambers": 3.5, "Sent to Executive": 3.7, "Became Law": 4}


def _ssl_context():
    """Default TLS context, falling back to certifi or the OS bundle when Python has no CA
    certificates installed (common with the python.org macOS installer). Verification stays on."""
    ctx = ssl.create_default_context()
    if ctx.cert_store_stats().get("x509_ca"):
        return ctx
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        pass
    for bundle in ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt"):
        if os.path.exists(bundle):
            return ssl.create_default_context(cafile=bundle)
    return ctx


SSL_CONTEXT = _ssl_context()


class APIError(Exception):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------- settings

def _read_env_file():
    values = {}
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                values[k.strip()] = v.strip().strip('"').strip("'")
    return values


def get_key(name):
    return os.environ.get(name) or _read_env_file().get(name) or ""


def save_keys(updates):
    """Write/replace KEY=value lines in .env, preserving other lines. Empty value removes the key."""
    lines = ENV_PATH.read_text(encoding="utf-8").splitlines() if ENV_PATH.exists() else []
    remaining = dict(updates)
    out = []
    for line in lines:
        k = line.split("=", 1)[0].strip() if "=" in line else None
        if k in remaining:
            v = remaining.pop(k)
            if v:
                out.append(f"{k}={v}")
            os.environ.pop(k, None)
        else:
            out.append(line)
    for k, v in remaining.items():
        if v:
            out.append(f"{k}={v}")
        os.environ.pop(k, None)
    ENV_PATH.write_text("\n".join(out) + ("\n" if out else ""), encoding="utf-8")
    try:
        os.chmod(ENV_PATH, 0o600)
    except OSError:
        pass


def settings_status():
    ck, ok = get_key("CONGRESS_API_KEY"), get_key("OPENSTATES_API_KEY")
    return {"congress_key_set": bool(ck), "openstates_key_set": bool(ok)}


def validate_key(kind, key):
    """Make one cheap request to check a key. Returns (ok, message)."""
    try:
        if kind == "congress":
            _http_get(f"{CONGRESS_API}/bill", {"api_key": key, "format": "json", "limit": 1}, use_cache=False)
        else:
            _http_get(f"{OPENSTATES_API}/jurisdictions", {"per_page": 1}, headers={"X-API-KEY": key}, use_cache=False)
        return True, "Key works."
    except APIError as e:
        return False, str(e)


# ---------------------------------------------------------------- http + cache

def _cache_path(url):
    return CACHE_DIR / (hashlib.sha1(url.encode()).hexdigest() + ".json")


def _http_get(url, params, headers=None, ttl=LIST_TTL, use_cache=True):
    # Cache key excludes credentials.
    public = {k: v for k, v in params.items() if k != "api_key"}
    cache_key = url + "?" + urllib.parse.urlencode(sorted(public.items(), key=lambda kv: kv[0]), doseq=True)
    path = _cache_path(cache_key)
    if use_cache and path.exists() and time.time() - path.stat().st_mtime < ttl:
        return json.loads(path.read_text(encoding="utf-8"))

    full = url + "?" + urllib.parse.urlencode(params, doseq=True)
    req = urllib.request.Request(full, headers={"Accept": "application/json",
                                                "User-Agent": "legislation-tracker/1.0", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=30, context=SSL_CONTEXT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        # Serve stale cache rather than failing outright when rate-limited.
        if use_cache and path.exists() and e.code == 429:
            return json.loads(path.read_text(encoding="utf-8"))
        if e.code == 429:
            raise APIError("Rate limit reached for this data source. Add your own free API key in Settings, "
                           "or try again later.", 429)
        if e.code in (401, 403):
            raise APIError("The API key was rejected. Check it in Settings.", 401)
        raise APIError(f"Data source returned HTTP {e.code}.")
    except (urllib.error.URLError, TimeoutError) as e:
        if use_cache and path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        raise APIError(f"Couldn't reach the data source ({getattr(e, 'reason', e)}).")

    if use_cache:
        CACHE_DIR.mkdir(exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
    return data


# ---------------------------------------------------------------- shared helpers

def match_topics(*texts):
    blob = " ".join(t for t in texts if t).lower()
    return [topic for topic, words in TOPICS.items() if any(w in blob for w in words)]


def _in_window(d, start, end):
    return bool(d) and start <= d[:10] <= end


def _classify(record, start, end):
    """Set change_type: NEW, STATUS_CHANGE, or ACTIVITY."""
    if _in_window(record.get("introduced_date"), start, end):
        record["change_type"] = "NEW"
    elif record.get("status_changed"):
        record["change_type"] = "STATUS_CHANGE"
    else:
        record["change_type"] = "ACTIVITY"
    return record


def _advance(current, new):
    """Return the status after applying `new`, never regressing (except failures/vetoes)."""
    if new is None:
        return current
    if current is None:
        return new
    if new in ("Vetoed", "Failed"):
        return new
    if current in ("Vetoed", "Failed") and new != "Became Law":
        return current
    if RANK.get(_rank_key(new), 0) > RANK.get(_rank_key(current), 0):
        return new
    if new == "Passed Both Chambers" and current.startswith("Passed"):
        return new
    return current


def _rank_key(status):
    if status.startswith("Passed") and status != "Passed Both Chambers":
        return "Passed"
    if status.startswith("Sent to"):
        return "Sent to Executive"
    return status


# ---------------------------------------------------------------- federal

BILL_TYPE_SLUG = {
    "HR": "house-bill", "S": "senate-bill", "HJRES": "house-joint-resolution",
    "SJRES": "senate-joint-resolution", "HCONRES": "house-concurrent-resolution",
    "SCONRES": "senate-concurrent-resolution", "HRES": "house-resolution", "SRES": "senate-resolution",
}
BILL_TYPE_LABEL = {"HR": "H.R.", "S": "S.", "HJRES": "H.J.Res.", "SJRES": "S.J.Res.",
                   "HCONRES": "H.Con.Res.", "SCONRES": "S.Con.Res.", "HRES": "H.Res.", "SRES": "S.Res."}


def congress_for(d):
    return (d.year - 1789) // 2 + 1


def _ordinal(n):
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def federal_status(text, origin_chamber=None):
    t = (text or "").lower()
    if "became public law" in t or "became private law" in t or "signed by president" in t:
        return "Became Law"
    if "vetoed" in t or "veto message" in t:
        return "Vetoed"
    if "presented to president" in t:
        return "Sent to President"
    if "failed of passage" in t or "failed to pass" in t or "failed passage" in t:
        return "Failed"
    if "resolving differences" in t or "cleared for white house" in t:
        return "Passed Both Chambers"
    if "message on senate action" in t:
        return "Passed Senate"
    if "message on house action" in t:
        return "Passed House"
    if "received in the senate" in t:
        return "Passed House"
    if "received in the house" in t:
        return "Passed Senate"
    if "passed" in t or ("agreed to" in t and ("senate" in t or "house" in t) and "motion" not in t):
        if "senate" in t:
            return "Passed Senate"
        if "house" in t:
            return "Passed House"
        return f"Passed {origin_chamber}" if origin_chamber else "Passed"
    if ("placed on" in t and "calendar" in t) or "held at the desk" in t:
        return "Pending Floor Vote"
    if "reported" in t:
        return "Reported by Committee"
    if "referred to" in t or "committee" in t or "hearings held" in t:
        return "In Committee"
    if "introduced" in t:
        return "Introduced"
    return None


def _federal_record(b, start, end):
    btype = (b.get("type") or "").upper()
    congress = b.get("congress")
    la = b.get("latestAction") or {}
    status = federal_status(la.get("text"), b.get("originChamber")) or "Active"
    # Status-defining actions inside the window mean the bill advanced in it.
    changed = _in_window(la.get("actionDate"), start, end) and (
        RANK.get(_rank_key(status), 0) >= 2 or status in ("Vetoed", "Failed"))
    rec = {
        "id": f"{btype.lower()}-{b.get('number')}-{congress}",
        "level": "federal",
        "jurisdiction": "U.S. Congress",
        "number": f"{BILL_TYPE_LABEL.get(btype, btype + ' ')}{b.get('number')}",
        "bill_type": btype,
        "bill_number": b.get("number"),
        "congress": congress,
        "session": f"{_ordinal(congress)} Congress" if congress else "",
        "title": b.get("title") or "",
        "chamber": b.get("originChamber") or "",
        "sponsor": None,
        "introduced_date": b.get("introducedDate"),
        "latest_action": la.get("text") or "",
        "latest_action_date": la.get("actionDate"),
        "status": status,
        "old_status": None,
        "status_changed": changed,
        "is_resolution": btype in ("HRES", "SRES", "HCONRES", "SCONRES"),
        "topics": match_topics(b.get("title")),
        "subjects": [],
        "actions": None,  # fetched on demand
        "url": f"https://www.congress.gov/bill/{_ordinal(congress)}-congress/{BILL_TYPE_SLUG.get(btype, 'bill')}/{b.get('number')}"
               if congress else None,
    }
    return _classify(rec, start, end)


def fetch_federal(start, end, keyword=None):
    key = get_key("CONGRESS_API_KEY")
    demo = not key
    key = key or DEMO_KEY
    max_pages = 1 if demo else 12
    limit = 250

    s, e = date.fromisoformat(start), date.fromisoformat(end)
    congresses = sorted({congress_for(s), congress_for(e)})

    def page(congress, offset):
        return _http_get(f"{CONGRESS_API}/bill/{congress}", {
            "api_key": key, "format": "json", "limit": limit, "offset": offset,
            "sort": "updateDate desc",
            "fromDateTime": f"{start}T00:00:00Z", "toDateTime": f"{end}T23:59:59Z",
        })

    raw, total = [], 0
    for c in congresses:
        first = page(c, 0)
        raw += first.get("bills", [])
        count = (first.get("pagination") or {}).get("count", len(raw))
        total += count
        offsets = [limit * i for i in range(1, max_pages) if limit * i < count]
        if offsets:
            with ThreadPoolExecutor(max_workers=4) as pool:
                for res in pool.map(lambda o: page(c, o), offsets):
                    raw += res.get("bills", [])

    seen, bills = set(), []
    for b in raw:
        la = (b.get("latestAction") or {}).get("actionDate")
        if not _in_window(la, start, end):
            continue  # updated for non-action reasons (e.g. new text) or outside window
        rec = _federal_record(b, start, end)
        if rec["id"] in seen:
            continue
        seen.add(rec["id"])
        bills.append(rec)

    if keyword:
        kw = keyword.lower()
        bills = [b for b in bills if kw in b["title"].lower() or kw in b["latest_action"].lower()]

    bills.sort(key=lambda b: b["latest_action_date"] or "", reverse=True)
    notes = []
    if demo:
        notes.append("Using Congress.gov's shared demo key (about 10 requests/hour). Add your free key in "
                     "Settings for complete, reliable results.")
    if len(raw) < total:
        notes.append(f"Scanned the {len(raw):,} most recently updated of {total:,} bills updated in this window.")
    if keyword:
        notes.append("Federal keyword search filters bill titles and latest actions in the scanned results.")
    return {"bills": bills, "notes": notes, "source": "Congress.gov", "using_demo_key": demo}


def fetch_federal_history(congress, btype, number, start, end):
    key = get_key("CONGRESS_API_KEY") or DEMO_KEY
    if btype.upper() not in BILL_TYPE_SLUG:
        raise APIError("Bad bill type", 400)
    try:
        base = f"{CONGRESS_API}/bill/{int(congress)}/{btype.lower()}/{int(number)}"
    except (TypeError, ValueError):
        raise APIError("Bad bill reference", 400)
    detail = _http_get(base, {"api_key": key, "format": "json"}, ttl=DETAIL_TTL).get("bill", {})
    acts = _http_get(base + "/actions", {"api_key": key, "format": "json", "limit": 250}, ttl=DETAIL_TTL)
    actions, seen = [], set()
    for a in acts.get("actions", []):
        k = (a.get("actionDate"), a.get("text"))
        if k in seen:
            continue
        seen.add(k)
        actions.append({"date": a.get("actionDate"), "text": a.get("text") or ""})
    actions.sort(key=lambda a: a["date"] or "")

    origin = detail.get("originChamber")
    before, now, passed = None, None, set()
    for a in actions:
        st = federal_status(a["text"], origin)
        if st and st.startswith("Passed ") and st != "Passed Both Chambers":
            passed.add(st)
            if len(passed) >= 2:
                st = "Passed Both Chambers"
        if a["date"] and a["date"] < start:
            before = _advance(before, st)
        if a["date"] and a["date"] <= end:
            now = _advance(now, st)
    sponsors = detail.get("sponsors") or []
    sp = sponsors[0] if sponsors else {}
    return {
        "sponsor": sp.get("fullName"),
        "policy_area": (detail.get("policyArea") or {}).get("name"),
        "old_status": before,
        "status": now,
        "actions": [a for a in actions if _in_window(a["date"], start, end)][::-1],
    }


# ---------------------------------------------------------------- states

def _chamber_name(org):
    org = org or {}
    cls = org.get("classification")
    name = org.get("name") or ""
    if cls == "upper":
        return name if name and name.lower() != "upper" else "Senate"
    if cls == "lower":
        return name if name and name.lower() != "lower" else "House"
    if cls == "legislature":
        return "Legislature"
    return name or None


def state_action_status(action, passed_chambers):
    cls = set(action.get("classification") or [])
    chamber = _chamber_name(action.get("organization"))
    if cls & {"became-law", "veto-override-passage"} or "executive-signature" in cls:
        return "Became Law"
    if "executive-veto" in cls:
        return "Vetoed"
    if "executive-receipt" in cls:
        return "Sent to Governor"
    if "passage" in cls:
        if chamber == "Legislature":
            return "Passed Legislature"
        if chamber:
            passed_chambers.add(chamber)
        if len(passed_chambers) >= 2:
            return "Passed Both Chambers"
        return f"Passed {chamber}" if chamber else "Passed"
    if cls & {"failure", "withdrawal", "committee-failure"}:
        return "Failed"
    if cls & {"committee-passage", "committee-passage-favorable", "reading-3"}:
        return "Reported by Committee"
    if "referral-committee" in cls:
        return "In Committee"
    if cls & {"introduction", "filing", "reading-1"}:
        return "Introduced"
    return None


def _state_record(b, start, end):
    actions = sorted(b.get("actions") or [], key=lambda a: (a.get("date") or "", a.get("order") or 0))
    before, now, passed = None, None, set()
    window_actions, latest = [], None
    for a in actions:
        d = (a.get("date") or "")[:10]
        if d > end:
            break
        st = state_action_status(a, passed)
        if d < start:
            before = _advance(before, st)
        now = _advance(now, st)
        latest = a
        if d >= start:
            window_actions.append({"date": d, "text": a.get("description") or ""})
    if not window_actions:
        return None

    sponsors = b.get("sponsorships") or []
    primary = next((s for s in sponsors if s.get("primary")), sponsors[0] if sponsors else None)
    org = b.get("from_organization") or {}
    abbr = ((b.get("jurisdiction") or {}).get("id") or "").split("state:")[-1].split("/")[0].upper()
    first_action = b.get("first_action_date") or (actions[0].get("date") if actions else None)
    now = now or "Introduced"
    rec = {
        "id": b.get("id"),
        "level": "state",
        "jurisdiction": (b.get("jurisdiction") or {}).get("name") or abbr,
        "number": b.get("identifier") or "",
        "session": b.get("session") or "",
        "title": b.get("title") or "",
        "chamber": _chamber_name(org) or "",
        "sponsor": primary.get("name") if primary else None,
        "introduced_date": (first_action or "")[:10] or None,
        "latest_action": (latest or {}).get("description") or b.get("latest_action_description") or "",
        "latest_action_date": ((latest or {}).get("date") or b.get("latest_action_date") or "")[:10],
        "status": now,
        "old_status": before,
        "status_changed": before is not None and before != now,
        "is_resolution": any("resolution" in c for c in b.get("classification") or []),
        "topics": match_topics(b.get("title"), " ".join(b.get("subject") or [])),
        "subjects": b.get("subject") or [],
        "actions": window_actions[::-1],
        "url": b.get("openstates_url"),
    }
    return _classify(rec, start, end)


def fetch_state(abbr, start, end, keyword=None):
    abbr = (abbr or "").upper()
    if abbr not in STATES:
        raise APIError("Unknown state", 400)
    key = get_key("OPENSTATES_API_KEY")
    if not key:
        raise APIError("State legislation needs a free OpenStates API key. Add it in Settings.", 401)

    per_page, max_pages = 20, 5
    params = {
        "jurisdiction": STATES[abbr], "action_since": start, "sort": "latest_action_desc",
        "include": ["actions", "sponsorships"], "per_page": per_page,
    }
    if keyword:
        params["q"] = keyword

    raw, total = [], 0
    for p in range(1, max_pages + 1):
        try:
            data = _http_get(f"{OPENSTATES_API}/bills", {**params, "page": p}, headers={"X-API-KEY": key})
        except APIError as e:
            if raw and e.status == 429:
                break  # keep what we have
            raise
        raw += data.get("results", [])
        pag = data.get("pagination") or {}
        total = pag.get("total_items", len(raw))
        if p >= (pag.get("max_page") or 1):
            break
        time.sleep(0.5)  # be polite to the free tier

    bills = [r for r in (_state_record(b, start, end) for b in raw) if r]
    bills.sort(key=lambda b: b["latest_action_date"] or "", reverse=True)
    notes = []
    if len(raw) < total:
        notes.append(f"Showing the {len(raw):,} bills with the most recent actions out of {total:,} "
                     f"with activity since {start}. Narrow the timeframe or search by keyword to see others.")
    return {"bills": bills, "notes": notes, "source": "OpenStates", "using_demo_key": False}


# ---------------------------------------------------------------- entry point

def fetch_live(level, start, end, state=None, keyword=None):
    try:
        s, e = date.fromisoformat(start), date.fromisoformat(end)
    except (TypeError, ValueError):
        raise APIError("Dates must be YYYY-MM-DD", 400)
    if s > e:
        raise APIError("Start date is after end date", 400)
    keyword = (keyword or "").strip() or None
    if level == "federal":
        result = fetch_federal(start, end, keyword)
    elif level == "state":
        result = fetch_state(state, start, end, keyword)
    else:
        raise APIError("level must be 'federal' or 'state'", 400)

    bills = result["bills"]
    result["counts"] = {
        "total": len(bills),
        "new": sum(b["change_type"] == "NEW" for b in bills),
        "advanced": sum(b["change_type"] == "STATUS_CHANGE" for b in bills),
        "became_law": sum(b["status"] == "Became Law" and b["change_type"] != "ACTIVITY" for b in bills),
    }
    result["topics"] = list(TOPICS)
    result["window"] = {"start": start, "end": end}
    return result
