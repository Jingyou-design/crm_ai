import json
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from app.policy.api.schema import WechatRemoteArticle, WechatTemplateArticle


WechatTemplateType = Literal[
    "application_notice",
    "general_notice",
    "policy_explanation",
    "list_publication",
]
TEMPLATE_DIR = (
    Path(__file__).parents[1] / "skills" / "government-wechat-publisher" / "templates"
)
TEMPLATE_STYLE_DIR = TEMPLATE_DIR / "compact"
TEMPLATE_DATA_PATH = TEMPLATE_DIR / "wechat_templates.json"


def load_wechat_template(
    template_type: WechatTemplateType,
) -> tuple[WechatRemoteArticle, list[WechatTemplateArticle], str]:
    from app.policy.api.schema import WechatRemoteArticle, WechatTemplateArticle

    try:
        data = json.loads(TEMPLATE_DATA_PATH.read_text(encoding="utf-8"))
        template = WechatRemoteArticle.model_validate(data["templates"][template_type])
        company = WechatTemplateArticle.model_validate(
            {**data["company_article"], "template_locked": True}
        )
        style_guide = (TEMPLATE_STYLE_DIR / f"{template_type}.html").read_text(
            encoding="utf-8"
        )
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise ValueError(
            "本地公众号模板不可用，请运行 python -m app.scripts.update_wechat_templates"
        ) from error
    if (
        not template.thumb_media_id
        or not company.content_html.strip()
        or not company.thumb_media_id
    ):
        raise ValueError(
            "本地公众号模板不完整，请运行 python -m app.scripts.update_wechat_templates"
        )
    return template, [company], style_guide
