import pytest
from pydantic import ValidationError

from app.policy.api.schema import NewsGenerateResponse


def test_news_requires_html_rich_text():
    with pytest.raises(ValidationError):
        NewsGenerateResponse(
            notification_id=1,
            title="测试",
            content_html="## Markdown 标题",
        )

    response = NewsGenerateResponse(
        notification_id=1,
        title="测试",
        content_html="<p>正文</p>",
    )
    assert response.content_html == "<p>正文</p>"
