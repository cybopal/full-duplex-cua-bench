"""Standard-library client for the news application (WordPress).

Read-only queries (story by title, saved stories, comments, report counts) with the SELECT-only database account.
"""
import os

from duplexcua.envs.web import image_names
from duplexcua.envs.web.clients import mysql
from duplexcua.envs.web.clients.mysql import sql_quote
from duplexcua.envs.web.urls import app_port, service_host

HOST = service_host("news")
PORT = app_port("news")
DB_PORT = int(os.environ.get("DUPLEXCUA_WEB_NEWS_DB_PORT", "19533"))
BASE_URL = f"http://{HOST}:{PORT}"
DB_NAME = "wordpress"
RO_USER, RO_PASSWORD = image_names.READ_ONLY_DB_USER, image_names.NEWS_DB_PASSWORD
USER, USER_EMAIL, USER_PASSWORD = "jordan-lee", "jordan.lee@example.com", "Cedar-Demo-2026"


def Db():
    """A connection with the SELECT-only account."""
    return mysql.Db(user=RO_USER, password=RO_PASSWORD, host=HOST, port=DB_PORT, database=DB_NAME)


# Seeded content is dated in 2027; anything Jordan writes during a run carries the real (earlier) clock, so the
# final-state checks tell new comments apart by id (> the last seeded comment id) instead of by date.


# ---------------------------------------------------------------------------------------------- PHP serialize
def php_unserialize(text):
    """Decode PHP serialize() output (arrays, strings, ints, floats, bools, null) into Python values; arrays become
    dicts keyed by int/str. Enough for the Favorites user meta."""
    data = text.encode("utf-8")

    def parse(pos):
        kind = data[pos:pos + 1]
        if kind == b"N":
            return None, pos + 2
        if kind in (b"i", b"d", b"b"):
            end = data.index(b";", pos)
            raw = data[pos + 2:end].decode()
            value = int(raw) if kind == b"i" else float(raw) if kind == b"d" else raw == "1"
            return value, end + 1
        if kind == b"s":
            colon = data.index(b":", pos + 2)
            n = int(data[pos + 2:colon])
            start = colon + 2
            return data[start:start + n].decode("utf-8"), start + n + 2
        if kind == b"a":
            colon = data.index(b":", pos + 2)
            n = int(data[pos + 2:colon])
            pos = colon + 2
            out = {}
            for _ in range(n):
                key, pos = parse(pos)
                value, pos = parse(pos)
                out[key] = value
            return out, pos + 1
        raise ValueError(f"unsupported PHP serialize type {kind!r} at {pos}")

    return parse(0)[0]


# ---------------------------------------------------------------------------------------------- read-only queries
def user_id(db, login=USER):
    return int(db.value(f"SELECT ID FROM wp_users WHERE user_login={sql_quote(login)}"))


def stories_by_title(db, title):
    """Published stories with exactly this title: [{"id", "title", "date"}] (date = 'YYYY-MM-DD')."""
    return [{"id": int(r["ID"]), "title": r["post_title"], "date": r["post_date"][:10]}
            for r in db.rows(f"SELECT ID, post_title, post_date FROM wp_posts WHERE post_type='post' "
                             f"AND post_status='publish' AND post_title={sql_quote(title)}")]


def story_titles(db, ids):
    if not ids:
        return {}
    rows = db.rows(f"SELECT ID, post_title FROM wp_posts WHERE ID IN ({','.join(str(int(i)) for i in ids)})")
    return {int(r["ID"]): r["post_title"] for r in rows}


def saved_ids(db, uid):
    """Post ids in the user's Favorites list (site 1), in saved order, without duplicates."""
    raw = db.value(f"SELECT meta_value FROM wp_usermeta WHERE user_id={int(uid)} AND meta_key='simplefavorites'")
    if not raw:
        return []
    out = []
    for site in php_unserialize(raw).values():
        if int(site.get("site_id", 1)) != 1:
            continue
        for pid in (site.get("posts") or {}).values():
            if int(pid) not in out:
                out.append(int(pid))
    return out


def comments_by(db, uid):
    """All comments written by the user: [{"id", "post", "parent", "status", "text"}]."""
    return [{"id": int(r["comment_ID"]), "post": int(r["comment_post_ID"]), "parent": int(r["comment_parent"]),
             "status": r["comment_approved"], "text": r["comment_content"]}
            for r in db.rows(f"SELECT comment_ID, comment_post_ID, comment_parent, comment_approved, comment_content "
                             f"FROM wp_comments WHERE user_id={int(uid)} ORDER BY comment_ID")]


PROFILE_META = ("nickname", "first_name", "last_name", "description")


def profile(db, uid):
    """The reader's public profile: display_name, email and the nickname / first / last name / description meta."""
    row = db.one(f"SELECT display_name, user_email FROM wp_users WHERE ID={int(uid)}")
    meta = {r["meta_key"]: r["meta_value"] or "" for r in db.rows(
        f"SELECT meta_key, meta_value FROM wp_usermeta WHERE user_id={int(uid)} AND meta_key IN "
        f"({','.join(sql_quote(k) for k in PROFILE_META)})")}
    return {"display_name": row["display_name"], "email": row["user_email"], **{k: meta.get(k, "") for k in PROFILE_META}}


def report_counts(db):
    """{comment_id: number of reports} for every comment with a Zeno report counter."""
    return {int(r["comment_id"]): int(r["meta_value"] or 0)
            for r in db.rows("SELECT comment_id, meta_value FROM wp_commentmeta WHERE meta_key='zrcmnt_reported'")}


def find_comment(db, post_id, author_login, text):
    """Comments on post_id by author_login whose text starts with `text`: list of ids."""
    rows = db.rows(f"SELECT c.comment_ID, c.comment_content FROM wp_comments c JOIN wp_users u ON u.ID=c.user_id "
                   f"WHERE c.comment_post_ID={int(post_id)} AND u.user_login={sql_quote(author_login)}")
    return [int(r["comment_ID"]) for r in rows if r["comment_content"].strip().startswith(text.strip())]
