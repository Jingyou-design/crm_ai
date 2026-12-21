import json

from app.policy.database import NotificationReviewConflict, connect, now


def enqueue(items: list[tuple[int, str]]) -> int:
    items = list(dict.fromkeys(items))
    ids = list({notification_id for notification_id, _ in items})
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        sources = {
            row["id"]: row
            for row in db.execute(
                "SELECT id, title, url, review_batch_id FROM notifications n "
                "WHERE review_status = 'approved' AND EXISTS (SELECT 1 FROM review_batches b "
                "WHERE b.id = n.review_batch_id AND b.submitted_at IS NOT NULL) "
                "AND id IN (SELECT value FROM json_each(?)) "
                "AND NOT EXISTS (SELECT 1 FROM generation_items g WHERE g.notification_id = n.id "
                "AND g.review_batch_id = n.review_batch_id)",
                (json.dumps(ids),),
            )
        }
        if len(sources) != len(ids):
            raise NotificationReviewConflict("部分通知尚未通过或已加入生成任务")
        task_id = db.execute(
            "INSERT INTO generation_tasks(created_at) VALUES (?) RETURNING id", (now(),)
        ).fetchone()[0]
        db.executemany(
            "INSERT INTO generation_items(task_id, notification_id, review_batch_id, title, url, channel) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                (
                    task_id,
                    notice_id,
                    sources[notice_id]["review_batch_id"],
                    sources[notice_id]["title"],
                    sources[notice_id]["url"],
                    channel,
                )
                for notice_id, channel in items
            ],
        )
    return task_id


def list_tasks() -> list[dict]:
    with connect() as db:
        rows = db.execute(
            """
            SELECT t.id, t.created_at, COUNT(*) AS total,
                   SUM(i.status = 'queued') AS queued, SUM(i.status = 'running') AS running,
                   SUM(i.status = 'done') AS done, SUM(i.status = 'failed') AS failed
            FROM generation_tasks t JOIN generation_items i ON i.task_id = t.id
            GROUP BY t.id ORDER BY t.id DESC
            """
        ).fetchall()
    return [dict(row) for row in rows]


def list_items(task_id: int) -> list[dict]:
    with connect() as db:
        rows = db.execute(
            "SELECT id, title, channel, status, media_id, 0 AS sync_pending FROM generation_items WHERE task_id = ? ORDER BY id",
            (task_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def resume_interrupted() -> None:
    with connect() as db:
        db.execute(
            "UPDATE generation_items SET status = 'queued' WHERE status = 'running'"
        )


def claim_next() -> dict | None:
    with connect() as db:
        row = db.execute(
            "UPDATE generation_items SET status = 'running' WHERE id = ("
            "SELECT id FROM generation_items WHERE status = 'queued' ORDER BY id LIMIT 1"
            ") RETURNING id, notification_id, channel"
        ).fetchone()
    return dict(row) if row else None


def finish(item_id: int, result: str | None) -> None:
    with connect() as db:
        db.execute(
            "UPDATE generation_items SET status = ?, draft_json = ? WHERE id = ? AND status = 'running'",
            ("done" if result is not None else "failed", result, item_id),
        )


def retry(task_id: int) -> None:
    with connect() as db:
        db.execute(
            "UPDATE generation_items SET status = 'queued' WHERE task_id = ? AND status = 'failed'",
            (task_id,),
        )


def get_draft(item_id: int) -> dict | None:
    with connect() as db:
        row = db.execute(
            "SELECT g.id, g.channel, g.url AS source_url, g.draft_json, g.media_id, p.published_at, "
            "0 AS sync_pending "
            "FROM generation_items g LEFT JOIN workbench_publications p ON p.item_id = g.id "
            "WHERE g.id = ? AND g.status = 'done'",
            (item_id,),
        ).fetchone()
    return dict(row) if row else None


def save_draft(item_id: int, title: str, body: str, media_id: str | None) -> None:
    with connect() as db:
        updated = db.execute(
            "UPDATE generation_items SET draft_json = json_set(draft_json, '$.title', ?, "
            "$.content_html, ?), "
            "media_id = ? WHERE id = ? AND status = 'done' AND media_id IS NULL "
            "AND (? IS NULL OR channel = 'wechat')",
            (title, body, media_id, item_id, media_id),
        ).rowcount
    if not updated:
        raise NotificationReviewConflict("稿件状态已变化，请刷新后重试")


def publish_workbench_news(item_id: int, title: str, body: str) -> str:
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        published = db.execute(
            "SELECT title, body, published_at FROM workbench_publications WHERE item_id = ?",
            (item_id,),
        ).fetchone()
        if published:
            if published["title"] != title or published["body"] != body:
                raise NotificationReviewConflict("此稿件已发布，请刷新后查看")
            return published["published_at"]
        updated = db.execute(
            "UPDATE generation_items SET draft_json = json_set(draft_json, '$.title', ?, '$.content_html', ?) "
            "WHERE id = ? AND channel = 'news' AND status = 'done' AND draft_json IS NOT NULL",
            (title, body, item_id),
        ).rowcount
        if not updated:
            raise NotificationReviewConflict("只有已生成的网站新闻可以发布到工作台")
        published_at = now()
        db.execute(
            "INSERT INTO workbench_publications(item_id, title, body, published_at) VALUES (?, ?, ?, ?)",
            (item_id, title, body, published_at),
        )
    return published_at


def list_workbench_news(before: int | None) -> tuple[list[dict], int | None]:
    page_size = 20
    query = (
        "SELECT p.id, p.title, p.body, p.published_at, "
        "g.url AS source_url, s.name AS source_name "
        "FROM workbench_publications p LEFT JOIN generation_items g ON g.id = p.item_id "
        "LEFT JOIN notifications n ON n.id = g.notification_id "
        "LEFT JOIN sites s ON s.id = n.site_id"
    )
    args = []
    if before is not None:
        query += " WHERE p.id < ?"
        args.append(before)
    with connect() as db:
        rows = db.execute(
            query + " ORDER BY p.id DESC LIMIT ?", [*args, page_size + 1]
        ).fetchall()
    items = [dict(row) for row in rows[:page_size]]
    return items, items[-1]["id"] if len(rows) > page_size else None
