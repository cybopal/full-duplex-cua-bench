"""Firefly III (finance): login (with the browser clock set to the site's "today"), URL conditions, read-only state
digest (REST API with the test user's token, GET only) and changes."""
import datetime
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

from duplexcua.envs.web.apps.page_rules import PageRules
from duplexcua.envs.web.clients.finance import (TODAY, USER_EMAIL, USER_PASSWORD, Api, account_rows, journal_rows,
                                                 piggy_rows, subscription_rows)
from duplexcua.envs.web.trial_state import per_trial, shutdown_pool
from duplexcua.envs.web.urls import app_url, task_url

BASE_URL = app_url("finance")
INSTALLS_CLOCK = True  # login() installs the browser clock
DISPLAY_NAME = "Firefly III"
ACCOUNT = USER_EMAIL


def _path(url):
    return urlparse(url).path


PREDICATES = {
    # Progress milestones: exclude the task landing page; retain alternate UI routes.
    "finance.payment_lookup": lambda url: PREDICATES["finance.account_page"](url) or PREDICATES["finance.transaction_page"](url) or PREDICATES["finance.delete_page"](url),
    "finance.piggy_create": lambda url: _path(url).rstrip("/") == "/piggy-banks/create",
    # a transaction list, the search, a transaction's page or its delete confirmation
    "finance.transaction_workspace": lambda url: _path(url).startswith(("/transactions", "/search")),
    # a payment's account / transaction / delete page, or a transaction list or search on the way there
    "finance.payment_or_list": lambda url: PREDICATES["finance.payment_lookup"](url) or PREDICATES["finance.transaction_workspace"](url),
    # the subscription list, a subscription's page or its edit form
    "finance.subscription_workspace": lambda url: _path(url).startswith("/subscriptions"),
    "finance.create_form": lambda url: _path(url).startswith("/transactions/create/"),
    "finance.edit_form": lambda url: re.match(r"^/transactions/(edit/\d+|mass/edit|bulk/edit)", _path(url)) is not None,
    "finance.transaction_page": lambda url: re.match(r"^/transactions/show/\d+", _path(url)) is not None,
    "finance.delete_page": lambda url: re.match(r"^/transactions/(delete/\d+|mass/delete)", _path(url)) is not None,
    "finance.subscription_form": lambda url: re.match(r"^/subscriptions/edit/\d+", _path(url)) is not None,
    "finance.subscription_page": lambda url: re.match(r"^/subscriptions/show/\d+", _path(url)) is not None,
    "finance.account_page": lambda url: re.match(r"^/accounts/show/\d+", _path(url)) is not None,
    "finance.transaction_list": lambda url: re.match(r"^/transactions/(withdrawal|deposit|transfers|all)\b",
                                                     _path(url)) is not None,
    "finance.search_results": lambda url: _path(url).startswith("/search"),
    "finance.budgets_page": lambda url: _path(url).startswith("/budgets"),
    "finance.piggy_banks": lambda url: _path(url).startswith("/piggy-banks"),
}

DOM_PREDICATES = PageRules("finance", PREDICATES)


async def login(page) -> None:
    # The server's "today" is TODAY; the browser's clock follows, so that date pickers and the
    # create form's default date agree with it (time of day stays real, time keeps flowing).
    now = datetime.datetime.now(datetime.timezone.utc)
    y, m, d = map(int, TODAY.split("-"))
    await page.context.clock.install(time=now.replace(year=y, month=m, day=d))
    await page.goto(f"{BASE_URL}/login")
    await page.fill("input[name=email]", USER_EMAIL)
    await page.fill("input[name=password]", USER_PASSWORD)
    await page.click("button[type=submit]")
    await page.wait_for_url(lambda url: "/login" not in url, wait_until="commit", timeout=30000)


async def start(page, start_url: str) -> None:
    await page.goto(task_url("finance", start_url))


_api = per_trial("finance", lambda: Api(base_url=BASE_URL))
_pool = per_trial("finance", lambda: ThreadPoolExecutor(4), shutdown_pool)


def _misc():
    """Budgets with their limits, tag names, category names."""
    budgets = {}
    for b in _api().all("/budgets"):
        limits = sorted((x["attributes"]["start"][:10], x["attributes"]["amount"], x["attributes"]["currency_code"])
                        for x in _api().all(f"/budgets/{b['id']}/limits", {"start": "2027-01-01", "end": "2027-12-31"}))
        budgets[b["id"]] = {"name": b["attributes"]["name"], "active": b["attributes"]["active"], "limits": limits}
    return {"budgets": budgets, "tags": sorted(t["attributes"]["tag"] for t in _api().all("/tags")),
            "categories": sorted(c["attributes"]["name"] for c in _api().all("/categories"))}


def state_digest() -> dict:
    """Flat dict: journals (every split as a row of user-visible fields), accounts, subscriptions, piggy banks, budgets
    with limits, tag and category names."""
    jobs = {"journals": lambda: journal_rows(_api()), "accounts": lambda: account_rows(_api()),
            "subscriptions": lambda: subscription_rows(_api()), "piggy_banks": lambda: piggy_rows(_api()), "misc": _misc}
    keys = list(jobs)
    out = dict(zip(keys, _pool().map(lambda k: jobs[k](), keys)))
    out.update(out.pop("misc"))
    return out


def _desc(row):
    return f"{row['type']} {row['date']} {row['amount']} {row['currency']} {row['source']} -> {row['destination']}"


def commits(prev: dict, cur: dict) -> list[dict]:
    """Commit events implied by two consecutive digests: [{"kind", "object", ...}]."""
    out = []
    j0, j1 = prev.get("journals", {}), cur.get("journals", {})
    out += [{"kind": "finance.transaction_created", "object": k, "row": _desc(j1[k])} for k in sorted(set(j1) - set(j0))]
    out += [{"kind": "finance.transaction_deleted", "object": k, "row": _desc(j0[k])} for k in sorted(set(j0) - set(j1))]
    for k in sorted(set(j0) & set(j1)):
        fields = sorted(f for f in j1[k] if j0[k].get(f) != j1[k][f])
        if fields:
            out.append({"kind": "finance.transaction_changed", "object": k, "fields": fields})
    a0, a1 = prev.get("accounts", {}), cur.get("accounts", {})
    for k in sorted(set(a0) | set(a1)):
        if k not in a0:
            if a1[k]["type"] != "cash":  # Firefly adds its hidden cash account by itself
                out.append({"kind": "finance.account_created", "object": a1[k]["name"], "type": a1[k]["type"]})
        elif k not in a1:
            out.append({"kind": "finance.account_deleted", "object": a0[k]["name"], "type": a0[k]["type"]})
        elif a0[k] != a1[k]:
            out.append({"kind": "finance.account_changed", "object": a1[k]["name"],
                        "fields": sorted(f for f in a1[k] if a0[k][f] != a1[k][f])})
    s0, s1 = prev.get("subscriptions", {}), cur.get("subscriptions", {})
    for k in sorted(set(s0) | set(s1)):
        if k not in s0:
            out.append({"kind": "finance.subscription_created", "object": s1[k]["name"]})
        elif k not in s1:
            out.append({"kind": "finance.subscription_deleted", "object": s0[k]["name"]})
        elif s0[k] != s1[k]:
            out.append({"kind": "finance.subscription_changed", "object": s1[k]["name"],
                        "fields": sorted(f for f in s1[k] if s0[k][f] != s1[k][f])})
    p0, p1 = prev.get("piggy_banks", {}), cur.get("piggy_banks", {})
    for k in sorted(set(p0) | set(p1)):
        if k not in p0:
            out.append({"kind": "finance.piggy_bank_created", "object": p1[k]["name"]})
        elif k not in p1:
            out.append({"kind": "finance.piggy_bank_deleted", "object": p0[k]["name"]})
        elif p0[k] != p1[k]:
            out.append({"kind": "finance.piggy_bank_changed", "object": p1[k]["name"],
                        "fields": sorted(f for f in p1[k] if p0[k][f] != p1[k][f])})
    if prev.get("budgets") != cur.get("budgets"):
        out.append({"kind": "finance.budget_changed", "object": "budgets"})
    for kind, key in (("finance.tag_created", "tags"), ("finance.category_created", "categories")):
        out += [{"kind": kind, "object": n} for n in sorted(set(cur.get(key, [])) - set(prev.get(key, [])))]
    return out
