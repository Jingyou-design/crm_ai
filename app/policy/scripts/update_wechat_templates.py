import json

import httpx

from app.policy.config import settings
from app.policy.tools.wechat_templates import TEMPLATE_DATA_PATH

WECHAT_API_BASE = "https://api.weixin.qq.com"
TEMPLATE_TITLES = {
    "申报通知": "application_notice",
    "通知公告": "general_notice",
    "政策解读": "policy_explanation",
    "名单公示": "list_publication",
}
TEMPLATE_COVERS = {
    "application_notice": "2XXm-7YXuH9Uy56SkSfAeJpcPX2FjD3Zd8xjc_Gw4QvsQBZVqz-hMvViYVULBp3h",
    "general_notice": "2XXm-7YXuH9Uy56SkSfAeIq93tCwUt60CWCp5CR5Av76cjS2TMtwJGcm08N4YtqE",
    "policy_explanation": "yb7hKv8IexKBYwi0r9FCQVf91XzTdf0bnLi4Dy-2Veact7rS8b09wekKzZ-RrKGB",
    "list_publication": "2XXm-7YXuH9Uy56SkSfAeOMHs0mzjAwIxL_UGWGcO0Eo8THit0Wkp21AEWJkA4YW",
}


def _wechat_result(response: httpx.Response) -> dict:
    response.raise_for_status()
    data = response.json()
    if code := int(data.get("errcode") or 0):
        raise ValueError(f"微信接口错误 {code}：{data.get('errmsg', '未知错误')}")
    return data


def _article(raw: dict) -> dict:
    return {
        "title": str(raw.get("title") or ""),
        "author": str(raw.get("author") or ""),
        "digest": str(raw.get("digest") or ""),
        "content_html": str(raw.get("content") or ""),
        "content_source_url": str(raw.get("content_source_url") or ""),
        "thumb_media_id": str(raw.get("thumb_media_id") or ""),
        "thumb_url": str(raw.get("thumb_url") or ""),
    }


def build_template_data(items: list[dict]) -> dict:
    templates = {}
    company_article = None
    for draft in items:
        articles = (draft.get("content") or {}).get("news_item") or []
        if not articles:
            continue
        first = articles[0]
        kind = TEMPLATE_TITLES.get(str(first.get("title") or "").strip()) or next(
            (
                candidate
                for candidate, cover_id in TEMPLATE_COVERS.items()
                if first.get("thumb_media_id") == cover_id
            ),
            None,
        )
        if kind:
            templates[kind] = _article(first)
        if kind == "application_notice":
            company_article = next(
                (
                    _article(article)
                    for article in articles[1:]
                    if "公司简介" in str(article.get("title") or "")
                    or "集团有限公司简介" in str(article.get("title") or "")
                ),
                None,
            )

    missing = TEMPLATE_COVERS.keys() - templates.keys()
    if missing:
        raise ValueError(f"公众号草稿箱缺少模板：{', '.join(sorted(missing))}")
    if not company_article:
        raise ValueError("申报通知模板缺少公司简介附带文章")
    if (
        not company_article["content_html"].strip()
        or not company_article["thumb_media_id"]
    ):
        raise ValueError("公司简介正文或封面不完整")
    return {"templates": templates, "company_article": company_article}


def fetch_template_data() -> dict:
    app_id = settings.wechat_app_id.strip()
    app_secret = settings.wechat_app_secret.strip()
    if not app_id or not app_secret:
        raise ValueError("请先配置 WECHAT_APP_ID 和 WECHAT_APP_SECRET")
    with httpx.Client(timeout=45) as client:
        token = _wechat_result(
            client.get(
                f"{WECHAT_API_BASE}/cgi-bin/token",
                params={
                    "grant_type": "client_credential",
                    "appid": app_id,
                    "secret": app_secret,
                },
            )
        ).get("access_token")
        if not token:
            raise ValueError("微信接口未返回 access_token")
        page = _wechat_result(
            client.post(
                f"{WECHAT_API_BASE}/cgi-bin/draft/batchget",
                params={"access_token": token},
                json={"offset": 0, "count": 20, "no_content": 0},
            )
        )
    return build_template_data(page.get("item") or [])


def main() -> None:
    data = fetch_template_data()
    temporary_path = TEMPLATE_DATA_PATH.with_suffix(".tmp")
    temporary_path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    temporary_path.replace(TEMPLATE_DATA_PATH)
    print(f"已更新本地公众号模板：{TEMPLATE_DATA_PATH}")


if __name__ == "__main__":
    main()
