# AI 日报 v4 —— AIHOT 融合增强版（飞书推送）

每天自动融合 **[AIHOT (aihot.news)](https://aihot.news)** 的多源聚簇热点、**GitHub 热门 Agent / Skill / MCP 开源项目**、**arXiv 论文**、**Hacker News 讨论** 与 **Product Hunt AI 产品**，由 DeepSeek 生成高信息密度全中文日报，部署为手机/暗色模式友好的 GitHub Pages 卡片网页，并通过**飞书机器人交互式卡片**每日推送。

---

## 每天你会收到什么？

🪽 **飞书交互式卡片**（北京时间每天 08:15）：
- 今日一句话头条
- 🔥 **今日必知**（1-3 条，优先取自 AIHOT 实时热点榜 + 每日要闻）
- ⭐ **热门 Skill / Agent 开源项目**（3-5 个，直出 Star 数、新星标识与项目亮点）
- 💬 大佬观点 / 📄 论文 / 📡 落地风向标速览 + 一键跳转完整网页日报

🌐 **完整卡片网页（6 大板块）**：

| 板块 | 核心信源（AIHOT 融合策略） | 数量 |
|---|---|---|
| **今日必知** | AIHOT 实时热点榜 + AIHOT 每日要闻 + 24h 精选（HN 补充） | 1-3 条 |
| **大佬说了啥** | AIHOT 行业大佬观点（X/博客/专访）+ HN 高赞评论补充 | 2-3 条 |
| **值得读的论文** | AIHOT 精选论文/评估研究 + arXiv 最新论文（大白话解读） | 1-2 篇 |
| **热门开源项目** | **GitHub 热门 Agent / Skill / MCP / Claude Code 工具（新星榜 + AIHOT 提及反哺）** | 3-5 个 |
| **落地风向标** | AIHOT 产品发布/商业化/实战工作流 + Product Hunt AI 产品 | 1-2 条 |
| **趋势洞察** | DeepSeek 基于全源数据提炼的深度判断 | 3 条 |

📧 **邮件备份**（可选）：若配置了 SMTP 密钥，同步发送精简摘要 + 网页链接。

---

## 飞书机器人配置（二选一即可）

进入仓库 **Settings → Secrets and variables → Actions → New repository secret**，按你使用的飞书机器人类型配置对应 Secret：

### 方式一：飞书群自定义机器人 Webhook（推荐，1 分钟搞定）

1. 在飞书里打开接收日报的群（也可以建一个只有你自己的单人群）
2. 群设置 → **群机器人** → **添加机器人** → 选择 **自定义机器人**
3. 复制生成的 Webhook 地址（形如 `https://open.feishu.cn/open-apis/bot/v2/hook/xxxxxxxx`）
4. （可选）如果开启了「签名校验」，同时复制加签密钥
5. 在 GitHub Secrets 中添加：

| Secret 名称 | 必填 | 说明 |
|---|---|---|
| `FEISHU_WEBHOOK_URL` | ✅ | 飞书自定义机器人 Webhook 地址 |
| `FEISHU_WEBHOOK_SECRET` | 可选 | 若机器人开启了签名校验则填写 |

### 方式二：飞书自建应用机器人（支持直接私聊推送）

如果你在飞书开放平台创建了自己的应用机器人：

| Secret 名称 | 必填 | 说明 |
|---|---|---|
| `FEISHU_APP_ID` | ✅ | 飞书应用 App ID（如 `cli_xxx`） |
| `FEISHU_APP_SECRET` | ✅ | 飞书应用 App Secret |
| `FEISHU_RECEIVE_ID` | ✅ | 接收者 ID（群聊 `oc_xxx` / 个人 `ou_xxx` / 邮箱） |
| `FEISHU_RECEIVE_ID_TYPE` | 可选 | `chat_id` / `open_id` / `email`，不填会自动根据前缀识别 |

---

## 其他 GitHub Secrets 说明

| Secret 名称 | 必填 | 说明 |
|---|---|---|
| `DEEPSEEK_API_KEY` | 推荐 | DeepSeek API Key（未配置时自动降级使用 AIHOT 中文兜底模板） |
| `PAGES_URL` | 推荐 | GitHub Pages 网址（如 `https://maxwin7373-wq.github.io/agent-daily-report`） |
| `SMTP_SERVER` / `SMTP_PORT` / `SMTP_USER` / `SMTP_PASSWORD` / `TO_EMAIL` | 可选 | 邮件备份渠道，不填则自动跳过 |
| `GH_PAT` | 可选 | 自定义 GitHub Token（不填会自动使用 GitHub Actions 内置 `GITHUB_TOKEN`） |

---

## 本地调试

无需安装任何第三方依赖（纯 Python 3.12 标准库）：

```bash
# 仅测试采集、渲染与飞书卡片构建（不实际发飞书/邮件）
python3 daily_report.py --dry-run --output-dir /tmp/ai-daily-preview
```

---

## 致谢与数据来源

- 热点聚合与精选数据来自 **[AIHOT (aihot.news)](https://aihot.news)** 公开只读 API（遵循其非商业个人使用与溯源规范）。
- 开源项目、论文与社区讨论补充来自 GitHub、arXiv、Hacker News 与 Product Hunt。
