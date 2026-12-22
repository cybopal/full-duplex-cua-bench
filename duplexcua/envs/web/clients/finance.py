"""Standard-library client for the finance application (Firefly III): its REST API (/api/v1, JSON) with the test
user's personal access token. Firefly keeps every user's books separate (the admin cannot read another user's
transactions), so state is read with that token, through GET endpoints only.

The access token is generated when the image is built or reset. It is read from the file a reset wrote
(``$DUPLEXCUA_WEB_WORK_DIR/scratch/finance/jordan.token``, with a control service), else from the deployment's
seed directory (``finance/keys/jordan.token``), else from ``TOKEN_PATH``.
"""
import json
import os
import urllib.error
import urllib.parse
import urllib.request

from duplexcua.envs.web.clients import seed
from duplexcua.envs.web.urls import data_dir, service_url

BASE_URL = service_url("finance")
DATA_DIR = data_dir("finance")
TOKEN_PATH = os.path.join(DATA_DIR, "keys", "jordan.token")
__getattr__ = seed.manifest_path_attribute("finance")  # MANIFEST_PATH, resolved on access
USER_EMAIL, USER_PASSWORD = "jordan.lee@example.com", "Cedar-Demo-2026-Jordan"  # Firefly wants >= 16 chars
TODAY = os.environ.get("DUPLEXCUA_WEB_FINANCE_TODAY", "2027-06-15")


class ApiError(Exception):
    def __init__(self, method, path, status, body):
        super().__init__(f"{method} {path} -> HTTP {status}: {body[:400]}")
        self.status = status


def read_token(path=TOKEN_PATH):
    """The test user's access token: the file at `path`, or the one in use (see the module docstring)."""
    if (path == TOKEN_PATH and os.environ.get("DUPLEXCUA_WEB_FINANCE_CONTROL_URL")
            and not os.environ.get("DUPLEXCUA_WEB_FINANCE_DATA") and os.environ.get("DUPLEXCUA_WEB_WORK_DIR")):
        runtime = os.path.join(os.environ["DUPLEXCUA_WEB_WORK_DIR"], "scratch", "finance", "jordan.token")
        if os.path.isfile(runtime):
            path = runtime
    if path == TOKEN_PATH:
        path = seed.deployment_file("finance", "keys/jordan.token") or path
    with open(path) as fh:
        return fh.read().strip()


class Api:
    def __init__(self, token=None, base_url=BASE_URL):
        self.base_url = base_url.rstrip("/")
        self.token = token

    def request(self, method, path, body=None, query=None, missing=False):
        url = f"{self.base_url}/api/v1{path}"
        if query:
            url += "?" + urllib.parse.urlencode(query, doseq=True)
        # Offline trigger validation imports the app without an attached snapshot.
        if not self.token:
            self.token = read_token()
        headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/vnd.api+json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                out = resp.read()
        except urllib.error.HTTPError as e:
            if missing and e.code == 404:
                return None
            raise ApiError(method, path, e.code, e.read().decode(errors="replace")) from None
        return json.loads(out) if out.strip() else {}

    def get(self, path, query=None, missing=False):
        return self.request("GET", path, query=query, missing=missing)

    def all(self, path, query=None):
        """Every item of a paginated list endpoint (JSON:API "data" arrays)."""
        out, page = [], 1
        while True:
            res = self.get(path, {**(query or {}), "page": page, "limit": 200})
            out += res.get("data", [])
            pages = res.get("meta", {}).get("pagination", {}).get("total_pages", 1)
            if page >= pages:
                return out
            page += 1


def money(value):
    """'80.000000000000' -> '80.00'; None and zero -> None (the edit form saves an empty foreign amount as 0)."""
    if value in (None, ""):
        return None
    out = f"{float(value):.2f}"
    return None if out in ("0.00", "-0.00") else out


def text(value):
    """Whitespace-normalised text, None for empty."""
    out = " ".join((value or "").split())
    return out or None


def journal_rows(api):
    """{journal id: row} for every transaction split of the user (opening balances included). A row has the fields a
    user sees and edits: group, type, date (YYYY-MM-DD), amount, currency, foreign amount / currency, source and
    destination (name, type), description, category, budget, subscription, tags (sorted), notes."""
    out = {}
    for group in api.all("/transactions", {"type": "all"}):
        for s in group["attributes"]["transactions"]:
            out[str(s["transaction_journal_id"])] = {
                "group": str(group["id"]), "type": s["type"], "date": s["date"][:10], "amount": money(s["amount"]),
                "currency": s["currency_code"], "foreign_amount": money(s.get("foreign_amount")),
                "foreign_currency": s.get("foreign_currency_code") if money(s.get("foreign_amount")) else None,
                "source": s["source_name"], "source_type": s["source_type"],
                "destination": s["destination_name"], "destination_type": s["destination_type"],
                "description": text(s["description"]), "category": s.get("category_name"),
                "budget": s.get("budget_name"), "subscription": s.get("subscription_name") or s.get("bill_name"),
                "tags": sorted(s.get("tags") or []), "notes": text(s.get("notes"))}
    return out


def account_rows(api):
    """{account id: {name, type, active, currency}} for every account of the user."""
    return {str(a["id"]): {"name": a["attributes"]["name"], "type": a["attributes"]["type"],
                           "active": a["attributes"]["active"], "currency": a["attributes"].get("currency_code")}
            for a in api.all("/accounts", {"type": "all"})}


def subscription_rows(api):
    """{subscription id: {name, active, amount_min, amount_max, currency, repeat_freq, date}} (Firefly's bills)."""
    return {str(b["id"]): {"name": b["attributes"]["name"], "active": b["attributes"]["active"],
                           "amount_min": money(b["attributes"]["amount_min"]),
                           "amount_max": money(b["attributes"]["amount_max"]),
                           "currency": b["attributes"]["currency_code"],
                           "repeat_freq": b["attributes"]["repeat_freq"], "date": b["attributes"]["date"][:10]}
            for b in api.all("/subscriptions")}


def budget_rows(api, ends=False):
    """{budget id: {name, active, limits: [[start (YYYY-MM-DD), amount, currency], ...] for 2027}}; ends=True appends
    each limit's end day (YYYY-MM-DD) as a fourth element (the seed manifest stores the three-element form)."""
    out = {}
    for b in api.all("/budgets"):
        limits = sorted([x["attributes"]["start"][:10], money(x["attributes"]["amount"]), x["attributes"]["currency_code"]]
                        + ([(x["attributes"]["end"] or "")[:10]] if ends else [])
                        for x in api.all(f"/budgets/{b['id']}/limits", {"start": "2027-01-01", "end": "2027-12-31"}))
        out[str(b["id"])] = {"name": b["attributes"]["name"], "active": b["attributes"]["active"], "limits": limits}
    return out


def piggy_rows(api):
    """{piggy bank id: {name, currency, target_amount, current_amount, target_date, accounts: {name: amount}, notes}}."""
    return {str(p["id"]): {"name": p["attributes"]["name"], "currency": p["attributes"]["currency_code"],
                           "target_amount": money(p["attributes"]["target_amount"]),
                           "current_amount": money(p["attributes"]["current_amount"]) or "0.00",
                           "target_date": (p["attributes"]["target_date"] or "")[:10] or None,
                           "accounts": {a["name"]: money(a["current_amount"]) or "0.00"
                                        for a in p["attributes"]["accounts"]},
                           "notes": text(p["attributes"]["notes"])}
            for p in api.all("/piggy-banks")}


def load_manifest(path=None):
    """The seed manifest: the file at `path`, or the one in use for this deployment."""
    if path is None:
        return seed.load_manifest("finance")
    with open(path) as fh:
        return json.load(fh)
