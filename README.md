# CRM AI 核心接口服务

独立的 FastAPI 服务，提供 CRM 客户端运行所需的 AI 接口。服务自带政策中心和企业智能分析代码，不通过 HTTP 调用 crawler_agent / policy / analysis 旧服务。

当前版本暴露 14 个 HTTP 接口：政策中心核心接口 11 个、企业智能分析接口 2 个、健康检查 1 个。

## 代码目录

- `app/policy/`：政策中心核心接口、抓取与发布流程、公众号模板。
- `app/analysis/`：企业分析接口、调研流程、报告模板与技能文件。

## 接口清单

### 政策中心核心接口（11 个）

#### 信息获取与抓取

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/sites/auto-register` | 分析网站、生成规则、注册来源并执行首次抓取 |
| POST | `/wechat/session` | 公众号登录会话：`action=start/status/cancel` |
| POST | `/wechat/sources/search` | 搜索微信公众号 |
| POST | `/wechat/sources` | 添加公众号来源并执行首次抓取 |
| POST | `/sites/{site_id}/refresh` | 用数据库里已有规则刷新指定站点 |
| POST | `/refresh` | 用数据库里已有规则刷新全部已启用来源 |

#### AI 生成与内容

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/contents/generate` | 同时生成网站新闻和公众号草稿，返回 `{ news, wechat }`；新闻正文为 HTML 富文本 `news.content_html` |
| GET | `/attachments/{archive_key}` | 打开附件预览页 |
| GET | `/attachments/{archive_key}/qrcode.png` | 获取附件二维码 |
| GET | `/attachments/{archive_key}/{file_token}` | 下载附件文件 |
| POST | `/wechat/drafts/sync` | 将公众号稿件同步到公众号草稿箱 |

说明：

- `/contents/generate` 直接从通知生成稿件，不再要求通知先通过审核。
- 附件接口提供 AI 生成公众号内容时使用的附件素材访问。
- 抓取执行器与定时调度器使用同一套规则执行逻辑；定时调度由 `CRAWLER_SCHEDULER_ENABLED` 控制。
- 不再暴露通知列表、来源列表、审核、异步生成任务、稿件工作台和新闻发布接口。
- 已移除 AI 阅卷模块和 `/learning/grading` 接口。

### 企业智能分析（2 个）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/analyze` | 生成企业分析报告 JSON |
| POST | `/analyze/export?format=docx`（或 `format=pdf`） | 将已保存报告字段渲染为 Word 或 PDF |

原 `/analyze/docx`、`/analyze/pdf` 已合并为 `/analyze/export?format=docx|pdf`。

### 健康检查

`GET /health`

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
