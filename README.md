# CRM AI 客户端接口服务

独立的 FastAPI 服务，提供 CRM 客户端运行所需的 AI 接口。服务自带政策中心、企业智能分析和学习中心试卷批阅代码，不通过 HTTP 调用 crawler_agent / policy / analysis 旧服务。

客户端 AI 接口共 14 个（政策中心 11、企业智能分析 2、学习中心试卷批阅 1），另有审批发布审核接口 3 个、生成稿件与工作台接口 7 个、抓取执行接口 2 个和 `GET /health`。

## 代码目录

- `app/policy/`：政策中心接口、抓取与发布流程、公众号模板。
- `app/ai_grading/`：AI 阅卷接口、评分流程与提示词。
- `app/analysis/`：企业分析接口、调研流程、报告模板与技能文件。

## 接口清单

### 政策中心（11 个）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/notifications` | 获取通知列表 |
| GET | `/sites` | 获取来源列表（只读，供政策获取页来源筛选） |
| POST | `/contents/generate` | 一次同时生成网站新闻和公众号草稿，返回 `{ news, wechat }`；新闻正文为 HTML 富文本 `news.content_html` |
| POST | `/wechat/drafts/sync` | 同步草稿到微信公众号 |
| POST | `/sites/auto-register` | 输入网站和需求，分析成功后直接注册 |
| POST | `/wechat/session` | 公众号登录会话：`action=start/status/cancel`，同时返回账号登录态 |
| POST | `/wechat/sources/search` | 搜索微信公众号 |
| POST | `/wechat/sources` | 添加选中的公众号来源 |
| GET | `/attachments/{archive_key}` | 附件预览页 |
| GET | `/attachments/{archive_key}/qrcode.png` | 附件二维码 |
| GET | `/attachments/{archive_key}/{file_token}` | 下载附件文件 |

客户端 AI 接口不包含审核、已读、站点管理、生成任务和工作台发布入口；审批发布页需要的审核批次、提交审核和审核接口已额外暴露，见下一节。`POST /contents/generate` 不再要求通知先通过审核，客户端可直接生成。

新闻生成结果直接使用 HTML 富文本，不再返回 Markdown；旧的 Markdown 新闻草稿仍可读取，新闻页会兼容旧数据展示。

### 审批发布审核（3 个，供审批发布页迁移使用）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/review-batches` | 获取审核批次及待审核/已通过数量 |
| POST | `/notifications/submit-review` | 将选中的通知提交审核批次 |
| POST | `/notifications/approve` | 审核通过批次内的选中通知，未选中项退回未提交 |

审批发布页和稿件工作台暂不使用 CRM 的 `/crm/policy/review-access` 权限接口，页面操作对能进入该页面的用户开放。来源筛选已改为调用本服务的 `GET /sites`。生成任务、稿件工作台和新闻发布见下一节；已读接口仍不暴露。

### 生成稿件与工作台（7 个）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/generation-tasks` | 为已审核通过的通知创建生成任务，`channel=news/wechat`，返回任务 ID |
| GET | `/generation-tasks/{id}/items` | 查看任务内逐条稿件状态 |
| POST | `/generation-tasks/{id}/retry` | 重试失败项 |
| GET | `/generation-items/{id}/draft` | 读取稿件，`channel` 区分新闻/公众号 |
| PUT | `/generation-items/{id}/draft` | 保存手工编辑的稿件 |
| POST | `/generation-items/{id}/workbench-publication` | 发布网站新闻到工作台，返回 `published_at` |
| GET | `/workbench-publications` | 读取工作台新闻列表 |

不提供任务列表查询（`GET /generation-tasks`）；工作台只查看当前任务。后台生成队列随服务启动。`POST /wechat/drafts/sync` 继续保留，工作台改为传 `articles`。

### 抓取执行（2 个）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/sites/{site_id}/refresh` | 手动刷新指定站点，使用数据库里已经保存的规则 |
| POST | `/refresh` | 手动刷新全部已启用来源 |

定时抓取调度器也使用同一套执行器；这两个接口只负责手动触发，不提供规则的编辑或来源管理。

### 企业智能分析（2 个）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/analyze` | 生成企业分析报告 JSON |
| POST | `/analyze/export?format=docx`（或 `format=pdf`） | 将已保存报告字段渲染为 Word 或 PDF |

原 `/analyze/docx`、`/analyze/pdf` 已合并为 `/analyze/export?format=docx|pdf`。

### 学习中心试卷批阅（1 个）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/learning/grading` | 一个模型 + 一个评分提示词；入参题目、满分、参考答案和考生答案，返回每题 `score`、`reason` 和总分 `total_score` |

目前 AI 批阅只处理 `填空`、`问答` 两种题型；单选、多选等客观题由客户端按精确匹配处理。该接口独立于内容生成接口，不调用政策中心的 `/contents/generate`。

CRM 试卷制作页通过 Java 的 `/crm/learning-review/suggestions` 调用阅卷。每批最多 12 题，保留原卷从 0 开始的题号。满分可用 `score` 或 CRM 的 `max_score`（0 至 100000）。每题的 `score` 和 `mark` 返回同一个建议分，最终成绩由管理员审核后定卷。

此外提供 `GET /health`。除只读的 `GET /sites` 和上面列的审核、生成、工作台和抓取执行接口外，规则编辑、来源新增/启停/删除、已读等管理类接口仍不在此服务中暴露。

`POST /notifications/{notification_id}/read` 已按要求移除。

## 数据与配置

- 政策中心使用自己的 SQLite 数据：`data/crawler-runtime.db`
- 附件存储：`data/attachments/`
- 微信登录态：`data/wechat_credentials.json`
- 配置：复制 `.env.example` 为 `.env` 后填写密钥；服务和测试都会读取 `.env`

历史数据（通知、来源、附件、微信登录态）不会自动从旧服务迁移；新服务启动为空库。

## 本地运行

```powershell
uv sync
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

## 测试

```powershell
uv run pytest -q
```

## Docker

```powershell
docker build -t crm-ai:local .
docker run --rm --env-file .env -p 8000:8000 -v ${PWD}/data:/app/data crm-ai:local
```

企业智能分析的 PDF 导出依赖镜像中的 LibreOffice；本地运行 PDF 相关功能时需安装 `soffice`。
