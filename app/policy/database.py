import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from app.policy.config import settings
from app.policy.tools.search import normalize_search_text

DB_PATH = Path(settings.crawler_db_path)


class SourceNotFoundError(LookupError):
    pass


class NotificationReviewConflict(ValueError):
    pass


REVIEW_STATUS_COLUMN = (
    "review_status TEXT NOT NULL DEFAULT 'unsubmitted' "
    "CHECK (review_status IN ('unsubmitted', 'pending', 'approved'))"
)

GENERATION_ITEMS_SQL = """
CREATE TABLE IF NOT EXISTS generation_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL REFERENCES generation_tasks(id),
    notification_id INTEGER NOT NULL REFERENCES notifications(id),
    review_batch_id INTEGER REFERENCES review_batches(id),
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    channel TEXT NOT NULL CHECK (channel IN ('news', 'wechat')),
    status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'done', 'failed')),
    draft_json TEXT,
    media_id TEXT,
    UNIQUE (notification_id, review_batch_id, channel)
)
"""

SCHEMA_SQL = f"""
CREATE TABLE IF NOT EXISTS sites (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    start_url TEXT NOT NULL UNIQUE,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    rule_json TEXT CHECK (rule_json IS NULL OR json_valid(rule_json)),
    source_type TEXT NOT NULL DEFAULT 'website' CHECK (source_type IN ('website', 'wechat')),
    source_key TEXT,
    deleted_at TEXT,
    last_crawled_at TEXT,
    last_error TEXT
);

CREATE TABLE IF NOT EXISTS review_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    submitted_at TEXT
);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    site_id INTEGER NOT NULL,
    section TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    published_at TEXT,
    discovered_at TEXT NOT NULL,
    read_at TEXT,
    is_project_application INTEGER NOT NULL DEFAULT 0 CHECK (is_project_application IN (0, 1)),
    {REVIEW_STATUS_COLUMN},
    review_batch_id INTEGER REFERENCES review_batches(id),
    UNIQUE (site_id, url),
    FOREIGN KEY (site_id) REFERENCES sites(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_notifications_latest
    ON notifications(published_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_notifications_site
    ON notifications(site_id, published_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_notifications_unread
    ON notifications(read_at, id DESC);

CREATE TABLE IF NOT EXISTS generation_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL
);
{GENERATION_ITEMS_SQL};
"""


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@contextmanager
def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    database = sqlite3.connect(DB_PATH, timeout=30)
    database.row_factory = sqlite3.Row
    database.create_function(
        "search_normalize", 1, normalize_search_text, deterministic=True
    )
    database.execute("PRAGMA foreign_keys=ON")
    database.execute("PRAGMA journal_mode=DELETE")
    database.execute("PRAGMA busy_timeout=30000")
    try:
        yield database
        database.commit()
    except Exception:
        database.rollback()
        raise
    finally:
        database.close()


def _table_columns(database: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in database.execute(f"PRAGMA table_info({table})")}


def _compact_rule(raw: str) -> str:
    payload = json.loads(raw)
    sections = payload.get("sections", [])
    for section in sections:
        section.pop("filters", None)
        request = section.get("request", {})
        if request.get("method") == "GET":
            request.pop("method")
        for key in ("params", "headers", "body"):
            if not request.get(key):
                request.pop(key, None)
        for field in section.get("fields", {}).values():
            if field:
                field.pop("formats", None)
                if field.get("attribute") == "text":
                    field.pop("attribute")
        pagination = section.get("pagination")
        if pagination:
            pagination.pop("step", None)
            pagination.pop("stop_when", None)
            defaults = {
                "encoding": "number",
                "start": 1,
                "page_field": "pageNo",
                "page_size_field": "pageSize",
                "page_size": 15,
            }
            for key, value in defaults.items():
                if pagination.get(key) == value:
                    pagination.pop(key)
        if section.get("content_path") is None:
            section.pop("content_path", None)
    rule = {
        "allowed_hosts": payload.get(
            "allowed_hosts", payload.get("site", {}).get("allowed_hosts", [])
        ),
        "sections": sections,
    }
    if payload.get("initial_requests"):
        rule["initial_requests"] = payload["initial_requests"]
    return json.dumps(rule, ensure_ascii=False, separators=(",", ":"))


def _compact_stored_rules(database: sqlite3.Connection) -> None:
    for row in database.execute(
        "SELECT id, rule_json FROM sites WHERE rule_json IS NOT NULL"
    ).fetchall():
        compact = _compact_rule(row["rule_json"])
        if compact != row["rule_json"]:
            database.execute(
                "UPDATE sites SET rule_json = ? WHERE id = ?", (compact, row["id"])
            )


def _migrate_legacy(database: sqlite3.Connection) -> None:
    sites = database.execute(
        """
        SELECT s.id, s.name, s.start_url, s.enabled, r.rule_json,
               (SELECT finished_at FROM crawl_runs
                WHERE site_id = s.id ORDER BY id DESC LIMIT 1) AS last_crawled_at,
               (SELECT error FROM crawl_runs
                WHERE site_id = s.id ORDER BY id DESC LIMIT 1) AS last_error
        FROM sites s JOIN crawler_rules r ON r.site_id = s.id
        ORDER BY s.id
        """
    ).fetchall()
    notifications = database.execute(
        """
        SELECT id, site_id, section, title, url, published_at,
               first_seen_at AS discovered_at, read_at
        FROM notifications ORDER BY id
        """
    ).fetchall()

    database.executescript(
        """
        PRAGMA foreign_keys=OFF;
        BEGIN IMMEDIATE;
        DROP TABLE crawl_runs;
        DROP TABLE crawler_rules;
        DROP TABLE notifications;
        DROP TABLE sites;
        """
        + SCHEMA_SQL
    )
    try:
        database.executemany(
            """
            INSERT INTO sites(
                id, name, start_url, enabled, rule_json, last_crawled_at, last_error
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    row["id"],
                    row["name"],
                    row["start_url"],
                    row["enabled"],
                    _compact_rule(row["rule_json"]),
                    row["last_crawled_at"],
                    row["last_error"],
                )
                for row in sites
            ],
        )
        database.executemany(
            """
            INSERT INTO notifications(
                id, site_id, section, title, url, published_at, discovered_at, read_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [tuple(row) for row in notifications],
        )
        database.commit()
    except Exception:
        database.rollback()
        raise
    finally:
        database.execute("PRAGMA foreign_keys=ON")


def _migrate_current_schema(database: sqlite3.Connection) -> None:
    sites = database.execute(
        """
        SELECT id, name, start_url, enabled, rule_json, last_crawled_at, last_error
        FROM sites ORDER BY id
        """
    ).fetchall()
    notifications = database.execute(
        """
        SELECT id, site_id, section, title, url, published_at, discovered_at, read_at
        FROM notifications ORDER BY id
        """
    ).fetchall()
    database.executescript(
        """
        PRAGMA foreign_keys=OFF;
        BEGIN IMMEDIATE;
        DROP TABLE notifications;
        DROP TABLE sites;
        """
        + SCHEMA_SQL
    )
    try:
        database.executemany(
            """
            INSERT INTO sites(
                id, name, start_url, enabled, rule_json, last_crawled_at, last_error
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [tuple(row) for row in sites],
        )
        database.executemany(
            """
            INSERT INTO notifications(
                id, site_id, section, title, url, published_at, discovered_at, read_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [tuple(row) for row in notifications],
        )
        database.commit()
    except Exception:
        database.rollback()
        raise
    finally:
        database.execute("PRAGMA foreign_keys=ON")


def _initialize_generation_items(database: sqlite3.Connection) -> None:
    if not database.in_transaction:
        database.execute("BEGIN IMMEDIATE")
    if "review_batch_id" not in _table_columns(database, "generation_items"):
        database.execute(
            "ALTER TABLE generation_items RENAME TO generation_items_legacy"
        )
        database.execute(GENERATION_ITEMS_SQL)
        database.execute(
            """
            INSERT INTO generation_items(
                id, task_id, notification_id, review_batch_id, title, url, channel,
                status, draft_json, media_id
            )
            SELECT g.id, g.task_id, g.notification_id,
                   (SELECT n.review_batch_id FROM notifications n WHERE n.id = g.notification_id), g.title,
                   g.url, g.channel, g.status, g.draft_json, g.media_id
            FROM generation_items_legacy g
            """
        )
        database.execute("DROP TABLE generation_items_legacy")
    database.execute(
        "CREATE INDEX IF NOT EXISTS idx_generation_items_task ON generation_items(task_id, id)"
    )
    database.execute(
        "CREATE INDEX IF NOT EXISTS idx_generation_items_queue ON generation_items(status, id)"
    )


def initialize() -> None:
    with connect() as database:
        columns = _table_columns(database, "sites")
        if columns and "rule_json" not in columns:
            _migrate_legacy(database)
        else:
            database.executescript(SCHEMA_SQL)
            site_info = {
                row["name"]: row
                for row in database.execute("PRAGMA table_info(sites)").fetchall()
            }
            notice_columns = _table_columns(database, "notifications")
            rule_info = site_info.get("rule_json")
            if (rule_info is not None and rule_info["notnull"]) or {
                "interpretation_url",
                "original_url",
            } & notice_columns:
                _migrate_current_schema(database)
        if "is_project_application" not in _table_columns(database, "notifications"):
            database.execute(
                "ALTER TABLE notifications ADD COLUMN is_project_application "
                "INTEGER NOT NULL DEFAULT 0 CHECK (is_project_application IN (0, 1))"
            )
        if "review_status" not in _table_columns(database, "notifications"):
            database.execute(
                f"ALTER TABLE notifications ADD COLUMN {REVIEW_STATUS_COLUMN}"
            )
        if "review_batch_id" not in _table_columns(database, "notifications"):
            database.execute(
                "ALTER TABLE notifications ADD COLUMN review_batch_id INTEGER REFERENCES review_batches(id)"
            )
        database.execute(
            "CREATE INDEX IF NOT EXISTS idx_notifications_review_batch "
            "ON notifications(review_batch_id, review_status)"
        )
        _initialize_generation_items(database)
        database.execute("""
            CREATE TABLE IF NOT EXISTS workbench_publications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_id INTEGER NOT NULL UNIQUE REFERENCES generation_items(id),
                title TEXT NOT NULL,
                body TEXT NOT NULL,
                published_at TEXT NOT NULL
            )
        """)
        database.execute(
            "UPDATE notifications SET review_status = 'unsubmitted', review_batch_id = NULL "
            "WHERE review_status = 'pending' AND (review_batch_id IS NULL OR review_batch_id IN ("
            "SELECT id FROM review_batches WHERE submitted_at IS NULL))"
        )
        columns = _table_columns(database, "sites")
        if "source_type" not in columns:
            database.execute(
                "ALTER TABLE sites ADD COLUMN source_type TEXT NOT NULL DEFAULT 'website'"
            )
        if "source_key" not in columns:
            database.execute("ALTER TABLE sites ADD COLUMN source_key TEXT")
        if "deleted_at" not in _table_columns(database, "sites"):
            database.execute("ALTER TABLE sites ADD COLUMN deleted_at TEXT")
        database.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_sites_source_key "
            "ON sites(source_type, source_key) WHERE source_key IS NOT NULL"
        )
        _compact_stored_rules(database)


# 注意：不要在这里恢复“删除超 3 年旧通知”的清理逻辑。
# notifications 表是唯一的去重账本（existing_notification_urls 按 site_id+url 判断新旧），
# 删掉的旧文章会在下一轮抓取时重新被判为“新”，反复调用分类模型形成死循环
# （2026-11 事故：桐庐等站点每 5 分钟重分类同一批 2022 年文章，24 小时消耗模型调用）。
# 旧文章按发布时间排序自然沉底，前端分页展示，无需删除。


def save_site(*, name: str, start_url: str, rule_json: str) -> int:
    with connect() as database:
        database.execute(
            """
            INSERT INTO sites(name, start_url, enabled, rule_json)
            VALUES (?, ?, 1, ?)
            ON CONFLICT(start_url) DO UPDATE SET
                name = excluded.name,
                enabled = 1,
                deleted_at = NULL,
                rule_json = excluded.rule_json
            """,
            (name, start_url, rule_json),
        )
        return database.execute(
            "SELECT id FROM sites WHERE start_url = ?", (start_url,)
        ).fetchone()["id"]


def save_wechat_source(*, name: str, fakeid: str) -> int:
    start_url = f"wechat://{fakeid}"
    with connect() as database:
        database.execute(
            """
            INSERT INTO sites(name, start_url, enabled, source_type, source_key)
            VALUES (?, ?, 1, 'wechat', ?)
            ON CONFLICT(start_url) DO UPDATE SET
                name = excluded.name, enabled = 1, deleted_at = NULL
            """,
            (name, start_url, fakeid),
        )
        return database.execute(
            "SELECT id FROM sites WHERE start_url = ?", (start_url,)
        ).fetchone()["id"]


def get_source(site_id: int) -> dict:
    with connect() as database:
        row = database.execute(
            """
            SELECT id AS site_id, name, source_type, source_key, rule_json, enabled
            FROM sites WHERE id = ? AND deleted_at IS NULL
            """,
            (site_id,),
        ).fetchone()
    if row is None:
        raise SourceNotFoundError(f"来源不存在：{site_id}")
    return dict(row)


def enabled_sources(source_type: str | None = None) -> list[dict]:
    # source_type: None=全部；"wechat"=仅公众号；"website"=仅网站来源。
    conditions = [
        "enabled = 1",
        "deleted_at IS NULL",
        "(source_type = 'wechat' OR rule_json IS NOT NULL)",
    ]
    if source_type == "wechat":
        conditions.append("source_type = 'wechat'")
    elif source_type == "website":
        conditions.append("source_type != 'wechat'")
    with connect() as database:
        rows = database.execute(
            f"""
            SELECT id AS site_id, name, source_type, source_key, rule_json
            FROM sites
            WHERE {" AND ".join(conditions)}
            ORDER BY id
            """
        ).fetchall()
    return [dict(row) for row in rows]


def list_sites() -> list[dict]:
    with connect() as database:
        rows = database.execute(
            """
            SELECT s.id, s.name, s.start_url, s.enabled, s.source_type, s.source_key,
                   (s.source_type = 'wechat' OR s.rule_json IS NOT NULL) AS configured,
                   s.last_crawled_at, s.last_error,
                   (SELECT COUNT(*) FROM notifications n WHERE n.site_id = s.id)
                       AS notification_count
            FROM sites s WHERE s.deleted_at IS NULL ORDER BY s.id DESC
            """
        ).fetchall()
        sections = {
            row["site_id"]: row["sections"].split("\x1f") if row["sections"] else []
            for row in database.execute(
                """
                SELECT site_id, GROUP_CONCAT(section, char(31)) AS sections
                FROM (SELECT DISTINCT site_id, section FROM notifications ORDER BY section)
                GROUP BY site_id
                """
            )
        }
    return [
        {
            **dict(row),
            "enabled": bool(row["enabled"]),
            "configured": bool(row["configured"]),
            "sections": sections.get(row["id"], []),
        }
        for row in rows
    ]


def set_site_enabled(site_id: int, enabled: bool) -> None:
    with connect() as database:
        if enabled:
            row = database.execute(
                "SELECT source_type, rule_json FROM sites WHERE id = ? AND deleted_at IS NULL",
                (site_id,),
            ).fetchone()
            if row is None:
                raise SourceNotFoundError(f"来源不存在：{site_id}")
            if row["source_type"] == "website" and row["rule_json"] is None:
                raise ValueError(f"网站尚未配置抓取规则：{site_id}")
        cursor = database.execute(
            "UPDATE sites SET enabled = ? WHERE id = ? AND deleted_at IS NULL",
            (int(enabled), site_id),
        )
        if cursor.rowcount == 0:
            raise SourceNotFoundError(f"来源不存在：{site_id}")


def delete_site(site_id: int) -> None:
    with connect() as database:
        database.execute(
            "UPDATE sites SET deleted_at = ?, enabled = 0 WHERE id = ? AND deleted_at IS NULL",
            (now(), site_id),
        )


def update_site_status(site_id: int, error: str | None) -> None:
    with connect() as database:
        database.execute(
            "UPDATE sites SET last_crawled_at = ?, last_error = ? WHERE id = ? AND deleted_at IS NULL",
            (now(), error, site_id),
        )


def existing_notification_urls(site_id: int, urls: list[str]) -> set[str]:
    with connect() as database:
        return {
            row["url"]
            for row in database.execute(
                "SELECT url FROM notifications WHERE site_id = ? "
                "AND url IN (SELECT value FROM json_each(?))",
                (site_id, json.dumps(urls)),
            )
        }


def save_notifications(site_id: int, items: list[dict]) -> dict[str, int]:
    timestamp = now()
    found = inserted = 0
    seen: set[str] = set()
    with connect() as database:
        if database.execute(
            "SELECT 1 FROM sites WHERE id = ? AND deleted_at IS NOT NULL", (site_id,)
        ).fetchone():
            return {"found": 0, "new": 0}
        existing = {
            row["url"]
            for row in database.execute(
                "SELECT url FROM notifications WHERE site_id = ?", (site_id,)
            )
        }
        for item in items:
            url = item["url"]
            if url in seen:
                continue
            seen.add(url)
            found += 1
            inserted += url not in existing
            database.execute(
                """
                INSERT INTO notifications(
                    site_id, section, title, url, published_at, discovered_at,
                    is_project_application
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(site_id, url) DO UPDATE SET
                    section = excluded.section,
                    title = excluded.title,
                    published_at = COALESCE(
                        excluded.published_at,
                        CASE WHEN date(notifications.published_at) IS NOT NULL
                             THEN notifications.published_at END
                    )
                """,
                (
                    site_id,
                    item["section"],
                    item["title"],
                    url,
                    item.get("date"),
                    timestamp,
                    item.get("is_project_application", False),
                ),
            )
    return {"found": found, "new": inserted}


def list_notifications(
    *,
    limit: int = 50,
    offset: int = 0,
    site_id: int | None = None,
    source_type: str | None = None,
    section: str | None = None,
    days: int | None = None,
    search_terms: list[str] | None = None,
    unread_only: bool = False,
    project_application_only: bool | None = None,
    review_status: str | None = None,
    review_batch_id: int | None = None,
) -> tuple[list[dict], int]:
    clauses = []
    params: list[object] = []
    if unread_only:
        clauses.append("n.read_at IS NULL")
    if project_application_only is not None:
        clauses.append("n.is_project_application = ?")
        params.append(project_application_only)
    if review_status is not None:
        clauses.append("n.review_status = ?")
        params.append(review_status)
    if review_batch_id is not None:
        clauses.append(
            "n.review_batch_id = ? AND EXISTS (SELECT 1 FROM review_batches b "
            "WHERE b.id = n.review_batch_id AND b.submitted_at IS NOT NULL)"
        )
        params.append(review_batch_id)
        if review_status == "approved":
            clauses.append(
                "NOT EXISTS (SELECT 1 FROM generation_items g WHERE g.notification_id = n.id "
                "AND g.review_batch_id = n.review_batch_id)"
            )
    if site_id is not None:
        clauses.append("n.site_id = ?")
        params.append(site_id)
    if source_type:
        clauses.append("s.source_type = ?")
        params.append(source_type)
    if section:
        clauses.append("n.section = ?")
        params.append(section)
    if days is not None:
        clauses.append(
            "date(COALESCE(n.published_at, n.discovered_at)) >= date('now', ?)"
        )
        params.append(f"-{days} days")
    normalized_terms = list(
        dict.fromkeys(
            normalized
            for term in search_terms or []
            if (normalized := normalize_search_text(term))
        )
    )
    searchable = "search_normalize(n.title || n.section)"
    if normalized_terms:
        clauses.append(
            f"({' OR '.join(f'{searchable} LIKE ?' for _ in normalized_terms)})"
        )
        params.extend(f"%{term}%" for term in normalized_terms)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    score_parts = []
    score_params: list[object] = []
    for index, term in enumerate(normalized_terms):
        score_parts.append(
            "CASE WHEN search_normalize(n.title) LIKE ? THEN ? "
            "WHEN search_normalize(n.section) LIKE ? THEN 5 ELSE 0 END"
        )
        pattern = f"%{term}%"
        score_params.extend((pattern, 100 if index == 0 else 20, pattern))
    score = " + ".join(score_parts) if score_parts else "0"
    with connect() as database:
        total = database.execute(
            f"""
            SELECT COUNT(*) FROM notifications n JOIN sites s ON s.id = n.site_id
            {where}
            """,
            params,
        ).fetchone()[0]
        rows = database.execute(
            f"""
            SELECT n.id, n.site_id, s.name AS site_name, s.source_type,
                   n.section, n.title, n.url,
                   n.published_at, n.discovered_at, n.read_at,
                   n.is_project_application, n.review_status, {score} AS relevance
            FROM notifications n JOIN sites s ON s.id = n.site_id
            {where}
            ORDER BY relevance DESC,
                     COALESCE(n.published_at, n.discovered_at) DESC, n.id DESC
            LIMIT ? OFFSET ?
            """,
            [*score_params, *params, limit, offset],
        ).fetchall()
    return [dict(row) for row in rows], total


def list_review_batches(day: str | None) -> list[dict]:
    with connect() as database:
        rows = database.execute(
            """
            SELECT b.id, b.submitted_at, COUNT(*) AS total,
                   SUM(n.review_status = 'pending') AS pending,
                   SUM(n.review_status = 'approved' AND NOT EXISTS (
                       SELECT 1 FROM generation_items g WHERE g.notification_id = n.id
                       AND g.review_batch_id = n.review_batch_id
                   )) AS approved
            FROM review_batches b JOIN notifications n ON n.review_batch_id = b.id
            WHERE b.submitted_at IS NOT NULL AND (? IS NULL OR date(b.submitted_at, '+8 hours') = ?)
            GROUP BY b.id HAVING pending > 0 OR approved > 0
            ORDER BY b.submitted_at DESC, b.id DESC
            """,
            (day, day),
        ).fetchall()
    return [dict(row) for row in rows]


def submit_notification_review(
    notification_ids: list[int], confirmed_resubmissions: list[int]
) -> None:
    ids = list(dict.fromkeys(notification_ids))
    with connect() as database:
        batch_id = database.execute(
            "INSERT INTO review_batches(submitted_at) VALUES (?)", (now(),)
        ).lastrowid
        cursor = database.execute(
            "UPDATE notifications SET review_status = 'pending', review_batch_id = ? "
            "WHERE id IN (SELECT value FROM json_each(?)) AND ("
            "(review_status = 'unsubmitted' AND review_batch_id IS NULL) OR "
            "(review_status = 'approved' AND id IN (SELECT value FROM json_each(?))))",
            (batch_id, json.dumps(ids), json.dumps(confirmed_resubmissions)),
        )
        if cursor.rowcount != len(ids):
            raise NotificationReviewConflict("部分通知状态已变化，请刷新后重新选择")


def finish_notification_review(batch_id: int, notification_ids: list[int]) -> None:
    ids = list(dict.fromkeys(notification_ids))
    with connect() as database:
        approved = database.execute(
            "UPDATE notifications SET review_status = 'approved' "
            "WHERE review_batch_id = ? AND review_status = 'pending' "
            "AND id IN (SELECT value FROM json_each(?))",
            (batch_id, json.dumps(ids)),
        ).rowcount
        if approved != len(ids):
            raise NotificationReviewConflict("部分通知状态已变化，请刷新后重新选择")
        cleared = database.execute(
            "UPDATE notifications SET review_status = 'unsubmitted', review_batch_id = NULL "
            "WHERE review_batch_id = ? AND review_status = 'pending'",
            (batch_id,),
        ).rowcount
        if not (approved or cleared):
            raise NotificationReviewConflict("这次审核已完成，请刷新后重新选择")


def mark_notification_read(notification_id: int) -> None:
    with connect() as database:
        cursor = database.execute(
            "UPDATE notifications SET read_at = ? WHERE id = ?",
            (now(), notification_id),
        )
        if cursor.rowcount == 0:
            raise ValueError(f"通知不存在：{notification_id}")


def get_notifications_by_ids(notification_ids: list[int]) -> list[dict]:
    unique_ids = list(dict.fromkeys(notification_ids))
    if not unique_ids:
        raise ValueError("请至少选择一条通知")
    placeholders = ",".join("?" for _ in unique_ids)
    with connect() as database:
        rows = database.execute(
            f"""
            SELECT n.id, n.site_id, n.title, n.url, n.published_at, n.discovered_at,
                   s.name AS site_name, s.source_type, s.rule_json, n.section, n.review_status
            FROM notifications n JOIN sites s ON s.id = n.site_id
            WHERE n.id IN ({placeholders})
            """,
            unique_ids,
        ).fetchall()
    items = {row["id"]: dict(row) for row in rows}
    missing = [item_id for item_id in unique_ids if item_id not in items]
    if missing:
        raise ValueError(f"通知不存在：{', '.join(map(str, missing))}")
    return [items[item_id] for item_id in unique_ids]


__all__ = [
    "DB_PATH",
    "connect",
    "enabled_sources",
    "existing_notification_urls",
    "get_notifications_by_ids",
    "get_source",
    "initialize",
    "list_notifications",
    "list_sites",
    "mark_notification_read",
    "save_notifications",
    "save_site",
    "save_wechat_source",
    "set_site_enabled",
    "update_site_status",
]
