#!/usr/bin/env python3
"""
AI 日报 v4 —— AIHOT 融合增强版（飞书机器人 + GitHub Pages）

信息源策略：
  1. AIHOT 公开 API (aihot.news) — 实时热点榜 / 每日要闻 / 精选动态 / 大佬观点 / 论文研究 / AI 产品与实战
  2. GitHub Search API（重点保留并增强）— 热门 Agent / Skill / MCP / Claude Code / AI 工具开源项目（含近期新星榜）
  3. arXiv API — 最新高价值 AI 论文（与 AIHOT 论文研究互补）
  4. Hacker News — AI 热议话题与高赞评论（与 AIHOT 大佬观点互补）
  5. Product Hunt RSS — 每日最新 AI 产品（与 AIHOT 产品/落地信号互补）
  6. TechCrunch AI RSS — 仅在 AIHOT 不可用时作为兜底信源

输出渠道：
  1. GitHub Pages 精美卡片网页（完整 6 大板块，手机/暗色模式友好）
  2. 飞书机器人交互式卡片推送（支持群自定义机器人 Webhook / 加签，以及飞书自建应用机器人）
"""

import argparse
import base64
import gzip
import hashlib
import hmac
import json
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone
from html import escape as html_escape
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------

AIHOT_BASE_URL = "https://aihot.news"
AIHOT_ACTOR_ID = (os.environ.get("AIHOT_ACTOR_ID") or "7c9e6679-7425-40de-944b-e07fc1f90ae7").strip()

KEYWORDS = [
    "agent", "skill", "skills", "mcp", "mcp-server", "claude-code", "claude-skill",
    "claude", "cursor", "plugin", "plugins", "superpowers", "ai-agent", "multi-agent",
    "codex", "openclaw", "agentic", "langchain", "langgraph", "crewai", "autogen",
    "rag", "llm", "gpt", "gemini", "prompt", "function-calling", "tool-use",
    "workflow", "copilot", "deepseek", "openai", "anthropic", "subagent", "cli",
]

STRONG_SKILL_AGENT_KW = (
    "skill", "skills", "agent", "agentic", "mcp", "claude", "codex",
    "cursor", "openclaw", "plugin", "plugins", "superpowers", "subagent", "copilot",
)

MAX_GITHUB_CANDIDATES = 15
MAX_HN_STORIES = 5
MAX_ARXIV_PAPERS = 5
CN_TZ = timezone(timedelta(hours=8))

GITHUB_REPO_RE = re.compile(r"https?://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)")
GITHUB_IGNORED_OWNERS = {
    "features", "sponsors", "trending", "topics", "orgs", "settings",
    "marketplace", "explore", "login", "signup", "pricing", "about",
    "collections", "events", "issues", "pulls", "notifications", "blog",
}

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 通用 HTTP（支持 gzip 压缩，满足 AIHOT API 要求）
# ---------------------------------------------------------------------------

def http_get(url, headers=None, timeout=30):
    hdrs = {
        "User-Agent": f"AIDailyReport/4.0 aihot-actor/{AIHOT_ACTOR_ID}",
        "Accept-Encoding": "gzip",
    }
    if headers:
        hdrs.update(headers)
    try:
        req = Request(url, headers=hdrs)
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            encoding = (resp.headers.get("Content-Encoding") or "").lower()
            if encoding == "gzip" or raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            return raw
    except (HTTPError, URLError, TimeoutError, OSError) as e:
        log.warning(f"HTTP GET 失败: {url} -> {e}")
        return None


def http_get_json(url, headers=None, timeout=30):
    data = http_get(url, headers=headers, timeout=timeout)
    if not data:
        return None
    try:
        return json.loads(data.decode("utf-8"))
    except Exception as e:
        log.warning(f"JSON 解析失败: {url} -> {e}")
        return None


def http_post_json(url, payload, headers=None, timeout=20):
    hdrs = {
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": "AIDailyReport/4.0",
    }
    if headers:
        hdrs.update(headers)
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = Request(url, data=body, headers=hdrs, method="POST")
    with urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        encoding = (resp.headers.get("Content-Encoding") or "").lower()
        if encoding == "gzip" or raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        return json.loads(raw.decode("utf-8"))


# ---------------------------------------------------------------------------
# 数据源 1：AIHOT 公开 API（aihot.news）
# ---------------------------------------------------------------------------

def _pick_aihot_link(item):
    links = item.get("links") or {}
    return links.get("original") or links.get("aihot") or links.get("story") or ""


def _extract_github_repos(text):
    repos = []
    if not text:
        return repos
    for match in GITHUB_REPO_RE.findall(text):
        clean = match.rstrip(".,;:!?)\"'").removesuffix(".git")
        parts = clean.split("/")
        if len(parts) == 2 and parts[0].lower() not in GITHUB_IGNORED_OWNERS:
            repos.append(f"{parts[0]}/{parts[1]}")
    return repos


def fetch_aihot():
    """
    从 AIHOT 公开只读 API 采集：
      - /api/v1/hot-topics（多源聚簇实时热点榜 Top 10）
      - /api/v1/dailies/latest（官方每日要闻）
      - /api/v1/items?mode=selected&window=24h&limit=30（24h 精选）
      - /api/v1/items?mode=all&window=24h&limit=60（24h 全分类高分池）
    单次运行仅 4 次请求，遵守 AIHOT 压缩与频率规范。
    """
    aihot_headers = {"Accept": "application/json"}

    hot_data = http_get_json(f"{AIHOT_BASE_URL}/api/v1/hot-topics", aihot_headers)
    daily_data = http_get_json(f"{AIHOT_BASE_URL}/api/v1/dailies/latest", aihot_headers)
    selected_data = http_get_json(
        f"{AIHOT_BASE_URL}/api/v1/items?mode=selected&window=24h&limit=30",
        aihot_headers,
    )
    all_data = http_get_json(
        f"{AIHOT_BASE_URL}/api/v1/items?mode=all&window=24h&limit=60",
        aihot_headers,
    )

    hot_topics = []
    for t in (hot_data or {}).get("items", [])[:10]:
        hot_topics.append({
            "rank": t.get("rank", 0),
            "title": t.get("title", ""),
            "source": (t.get("source") or {}).get("name", "AIHOT"),
            "source_count": t.get("sourceCount", 1),
            "signal_count": t.get("signalCount", 0),
            "source_names": t.get("sourceNames", []),
            "url": _pick_aihot_link(t),
            "aihot_url": (t.get("links") or {}).get("story") or (t.get("links") or {}).get("aihot", ""),
        })

    daily_report = {}
    report_obj = (daily_data or {}).get("report")
    if report_obj:
        sections_items = []
        for sec in report_obj.get("sections", []):
            label = sec.get("label", "")
            for it in sec.get("items", []):
                sections_items.append({
                    "section": label,
                    "title": it.get("title", ""),
                    "summary": it.get("summary", ""),
                    "source": (it.get("source") or {}).get("name", "AIHOT"),
                    "url": _pick_aihot_link(it),
                    "aihot_url": (it.get("links") or {}).get("aihot", ""),
                })
        highlights = []
        for it in report_obj.get("highlights", []):
            highlights.append({
                "title": it.get("title", ""),
                "summary": it.get("summary", ""),
                "source": (it.get("source") or {}).get("name", "AIHOT"),
                "url": _pick_aihot_link(it),
                "aihot_url": (it.get("links") or {}).get("aihot", ""),
            })
        daily_report = {
            "date": report_obj.get("date", ""),
            "url": (report_obj.get("links") or {}).get("aihot", f"{AIHOT_BASE_URL}/daily"),
            "lead": report_obj.get("lead") or {},
            "sections_items": sections_items,
            "highlights": highlights,
        }

    # 合并 selected + all 并按 id 去重
    merged = {}
    for src_payload in (selected_data, all_data):
        for it in (src_payload or {}).get("items", []):
            item_id = it.get("id")
            if not item_id:
                continue
            normalized = {
                "id": item_id,
                "title": it.get("title", ""),
                "summary": it.get("summary", ""),
                "category": it.get("category", "industry"),
                "score": it.get("score") or 0,
                "selected": bool(it.get("selected")),
                "reason": it.get("reason") or "",
                "source": (it.get("source") or {}).get("name", "AIHOT"),
                "url": _pick_aihot_link(it),
                "aihot_url": (it.get("links") or {}).get("aihot", ""),
            }
            if item_id not in merged or (normalized["selected"] and not merged[item_id]["selected"]):
                merged[item_id] = normalized

    all_items = sorted(
        merged.values(),
        key=lambda x: (1 if x["selected"] else 0, x["score"]),
        reverse=True,
    )

    by_category = {
        "selected": [x for x in all_items if x["selected"]][:12],
        "opinion": [x for x in all_items if x["category"] == "opinion"][:10],
        "paper": [x for x in all_items if x["category"] == "paper"][:8],
        "ai-products": [x for x in all_items if x["category"] == "ai-products"][:8],
        "tip": [x for x in all_items if x["category"] == "tip"][:8],
        "industry": [x for x in all_items if x["category"] in ("industry", "ai-models")][:12],
    }

    # 提取 AIHOT 中提及的 GitHub 开源仓库，反哺热门开源项目板块
    mentioned_repos = []
    seen_repos = set()
    for it in all_items:
        for field in (it.get("url", ""), it.get("summary", ""), it.get("title", "")):
            for repo_name in _extract_github_repos(field):
                key = repo_name.lower()
                if key not in seen_repos:
                    seen_repos.add(key)
                    mentioned_repos.append(repo_name)
    for t in hot_topics:
        for repo_name in _extract_github_repos(t.get("url", "")):
            key = repo_name.lower()
            if key not in seen_repos:
                seen_repos.add(key)
                mentioned_repos.append(repo_name)

    ok = bool(hot_topics or daily_report or all_items)
    return {
        "ok": ok,
        "hot_topics": hot_topics,
        "daily_report": daily_report,
        "by_category": by_category,
        "all_items_count": len(all_items),
        "mentioned_github_repos": mentioned_repos[:6],
    }


# ---------------------------------------------------------------------------
# 免费免 Key 中文翻译（用于无 LLM / Key 失效时保证 GitHub 与论文全中文可读）
# ---------------------------------------------------------------------------

def _is_mostly_chinese(text):
    if not text:
        return True
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    return cjk >= 8 and (cjk / max(len(text), 1)) >= 0.25


def _polish_ai_zh(text):
    """修正常见机翻 AI 术语，使中文简介更贴近开发者阅读习惯。"""
    replacements = [
        ("代理技能", "Agent Skill"),
        ("编码代理", "编程 Agent"),
        ("软件代理", "软件 Agent"),
        ("AI 代理", "AI Agent"),
        ("座席", "Agent"),
    ]
    for old, new in replacements:
        text = text.replace(old, new)
    return text


def translate_to_zh(text):
    text = re.sub(r"\s+", " ", (text or "")).strip()
    if not text or _is_mostly_chinese(text):
        return text

    # 1. Google Translate 公开接口（免 Key）
    try:
        url = (
            "https://translate.googleapis.com/translate_a/single"
            f"?client=gtx&sl=auto&tl=zh-CN&dt=t&q={quote(text[:500])}"
        )
        data = http_get_json(url, {"User-Agent": "Mozilla/5.0"}, timeout=12)
        if isinstance(data, list) and data and isinstance(data[0], list):
            zh = "".join(seg[0] for seg in data[0] if isinstance(seg, list) and seg and seg[0]).strip()
            if zh:
                return _polish_ai_zh(zh)
    except Exception:
        pass

    # 2. MyMemory 备选接口（免 Key）
    try:
        url = f"https://api.mymemory.translated.net/get?q={quote(text[:400])}&langpair=en|zh-CN"
        data = http_get_json(url, {"User-Agent": "Mozilla/5.0"}, timeout=12)
        zh = ((data or {}).get("responseData") or {}).get("translatedText", "").strip()
        if zh and "MYMEMORY WARNING" not in zh.upper():
            return _polish_ai_zh(zh)
    except Exception:
        pass

    return text


# ---------------------------------------------------------------------------
# 数据源 2：GitHub 时下最热 / 涨星最快 Agent & Skill 项目（Trending + Search + AIHOT）
# ---------------------------------------------------------------------------

def fetch_github_trending(since="daily"):
    """抓取 GitHub Trending（daily / weekly）获取真实今日/本周涨星数据。"""
    raw = http_get(
        f"https://github.com/trending?since={since}",
        {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"},
        timeout=20,
    )
    if not raw:
        return {}
    html_text = raw.decode("utf-8", errors="ignore")
    results = {}
    period_re = re.compile(r"([\d,]+)\s+stars\s+(?:today|this week)", re.I)

    for block in html_text.split('<article class="Box-row">')[1:]:
        m_repo = re.search(r'<h2[^>]*>.*?href="/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)"', block, re.S)
        if not m_repo:
            continue
        full_name = m_repo.group(1).strip()
        m_desc = re.search(r'<p[^>]*>(.*?)</p>', block, re.S)
        desc = ""
        if m_desc:
            desc = re.sub(r"<[^>]+>", " ", m_desc.group(1))
            desc = re.sub(r"\s+", " ", desc).strip()
        m_stars = period_re.search(block)
        period_stars = int(m_stars.group(1).replace(",", "")) if m_stars else 0
        results[full_name.lower()] = {
            "name": full_name,
            "description": desc,
            "period_stars": period_stars,
        }
    return results


def _fetch_repo_readme_excerpt(full_name, headers):
    """当仓库 description 过短时，从 README 提取首段有实质内容的用途说明。"""
    readme_headers = dict(headers)
    readme_headers["Accept"] = "application/vnd.github.raw+json"
    raw = http_get(f"https://api.github.com/repos/{full_name}/readme", readme_headers, timeout=12)
    if not raw:
        return ""
    text = raw.decode("utf-8", errors="ignore")
    # 去掉代码块与 HTML 块
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"<!--.*?-->", " ", text, flags=re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    # 去掉徽章图片与纯链接图片
    text = re.sub(r"\[!\[[^\]]*\]\([^\)]*\)\]\([^\)]*\)", " ", text)
    text = re.sub(r"!\[[^\]]*\]\([^\)]*\)", " ", text)
    # Markdown 链接保留可见文本
    text = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", text)

    paragraphs = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith(("#", ">", "|", "---", "===", "*", "-")):
            continue
        s = re.sub(r"[`*_~]+", "", s).strip()
        if len(s) >= 28 and not s.lower().startswith(("http", "npm ", "pip ", "git ", "brew ", "curl ")):
            paragraphs.append(s)
        if len(" ".join(paragraphs)) >= 180:
            break
    return " ".join(paragraphs)[:260]


def fetch_github(token=None, extra_repos=None):
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    now_utc = datetime.now(timezone.utc)
    week_ago = (now_utc - timedelta(days=7)).strftime("%Y-%m-%d")
    two_weeks_ago = (now_utc - timedelta(days=14)).strftime("%Y-%m-%d")
    month_ago = (now_utc - timedelta(days=30)).strftime("%Y-%m-%d")

    repos = {}
    aihot_mentioned_set = {r.lower() for r in (extra_repos or [])}

    # 1. GitHub Trending 今日热榜 & 本周热榜（最真实的当下涨星最快榜）
    trending_daily = fetch_github_trending("daily")
    trending_weekly = fetch_github_trending("weekly")
    log.info(f"   GitHub Trending: 今日 {len(trending_daily)} 个 / 本周 {len(trending_weekly)} 个")

    trending_candidates = {}
    for key, info in list(trending_daily.items()) + list(trending_weekly.items()):
        combined = f"{info['name']} {info.get('description', '')}".lower()
        if any(kw in combined for kw in KEYWORDS):
            trending_candidates[key] = info["name"]

    for repo_name in list(trending_candidates.values())[:12]:
        item = http_get_json(f"https://api.github.com/repos/{repo_name}", headers, timeout=12)
        if item and item.get("full_name") and not item.get("archived"):
            repos[item["full_name"]] = item

    # 2. 补充 AIHOT 当日提及的开源仓库
    for repo_name in (extra_repos or [])[:4]:
        if repo_name not in repos:
            item = http_get_json(f"https://api.github.com/repos/{repo_name}", headers, timeout=12)
            if item and item.get("full_name") and not item.get("archived"):
                repos[item["full_name"]] = item

    # 3. GitHub Search API：极速爆发新星 + Skill / Agent / MCP 专项
    queries = [
        # 最近 7 天刚诞生就爆火的 Agent / Skill / MCP / Claude / Codex 项目
        f"(agent OR skill OR mcp OR claude OR codex OR openclaw) created:>{week_ago} stars:>=30",
        # 最近 30 天内新建的爆发项目
        f"(agent OR skill OR mcp OR claude-code OR codex OR openclaw) created:>{month_ago} stars:>=80",
        # Skill 专项（覆盖未打 topic 的爆款 Skill 合集与工具）
        f"(\"agent skill\" OR \"agent skills\" OR \"claude skill\" OR \"claude-code\" OR \"codex skill\") pushed:>{two_weeks_ago} stars:>=30",
        # topic:agent-skill / claude-code / mcp-server / ai-agent 专项
        f"topic:agent-skill pushed:>{two_weeks_ago} stars:>=20",
        f"topic:claude-code pushed:>{two_weeks_ago} stars:>=50",
        f"topic:mcp-server pushed:>{two_weeks_ago} stars:50..35000",
    ]

    for q in queries:
        url = f"https://api.github.com/search/repositories?q={quote(q)}&sort=stars&order=desc&per_page=8"
        data = http_get_json(url, headers)
        if data and "items" in data:
            for item in data["items"]:
                if not item.get("archived") and not item.get("fork"):
                    repos[item["full_name"]] = item

    candidates = []
    for repo in repos.values():
        full_name = repo.get("full_name", "")
        key = full_name.lower()
        stars = repo.get("stargazers_count", 0)
        desc = (repo.get("description") or "").strip()
        topics = repo.get("topics") or []
        combined = f"{full_name} {desc} {' '.join(topics)}".lower()

        stars_today = (trending_daily.get(key) or {}).get("period_stars", 0)
        stars_week = (trending_weekly.get(key) or {}).get("period_stars", 0)
        is_aihot_ref = key in aihot_mentioned_set
        is_trending = stars_today > 0 or stars_week > 0

        if not is_aihot_ref and not is_trending and (stars < 25 or not any(kw in combined for kw in KEYWORDS)):
            continue
        if is_trending and not any(kw in combined for kw in KEYWORDS):
            continue

        created = repo.get("created_at", "")
        age_days = 365
        if created:
            try:
                ct = datetime.fromisoformat(created.replace("Z", "+00:00"))
                age_days = max((now_utc - ct).days, 1)
            except ValueError:
                pass

        is_new = age_days <= 30
        stars_per_day = round(stars / age_days, 1)
        is_skill_or_agent = any(kw in combined for kw in STRONG_SKILL_AGENT_KW)

        if stars_today > 0:
            growth_label = f"🔥今日 +{stars_today:,}★"
        elif stars_week > 0:
            growth_label = f"📈本周 +{stars_week:,}★"
        elif is_new:
            growth_label = f"✨新星 · 日均 +{stars_per_day}★"
        else:
            growth_label = f"日均 +{stars_per_day}★"

        # 排序分：优先「当下今日/本周涨星最快」+「近期新星高速爆发」+「Skill/Agent 核心相关」
        rank_score = (
            min(stars_today * 2.2, 1400)
            + (420 if stars_today >= 100 else 0)
            + min(stars_week * 0.45, 750)
            + (220 if stars_week >= 300 else 0)
            + min(stars_per_day * 1.6, 650)
            + (240 if age_days <= 14 else (140 if is_new else 0))
            + (260 if is_skill_or_agent else 0)
            + (200 if is_aihot_ref else 0)
        )

        candidates.append({
            "name": full_name,
            "url": repo.get("html_url", ""),
            "description": desc or "暂无描述",
            "readme_excerpt": "",
            "stars": stars,
            "stars_today": stars_today,
            "stars_week": stars_week,
            "forks": repo.get("forks_count", 0),
            "language": repo.get("language") or "未知",
            "topics": topics[:6],
            "is_new": is_new,
            "age_days": age_days,
            "stars_per_day": stars_per_day,
            "growth_label": growth_label,
            "from_aihot": is_aihot_ref,
            "_rank_score": rank_score,
        })

    candidates.sort(key=lambda r: r["_rank_score"], reverse=True)
    top_candidates = candidates[:MAX_GITHUB_CANDIDATES]

    # 对前 6 个重点候选，若官方简介过短（如仅 "Agent skills"），自动读取 README 首段补充用途说明
    for c in top_candidates[:6]:
        if len(c["description"]) < 45 or c["description"] == "暂无描述":
            excerpt = _fetch_repo_readme_excerpt(c["name"], headers)
            if excerpt:
                c["readme_excerpt"] = excerpt

    for c in top_candidates:
        c.pop("_rank_score", None)
    return top_candidates


# ---------------------------------------------------------------------------
# 数据源 3：arXiv 最新 AI 论文（与 AIHOT 论文研究互补）
# ---------------------------------------------------------------------------

def fetch_arxiv():
    categories = ["cs.AI", "cs.CL", "cs.LG", "cs.MA"]
    query = "+OR+".join(f"cat:{c}" for c in categories)
    url = f"https://export.arxiv.org/api/query?search_query={query}&sortBy=submittedDate&sortOrder=descending&start=0&max_results=15"
    data = http_get(url, timeout=20)
    if not data:
        return []

    text = data.decode("utf-8", errors="ignore")
    papers = []
    entries = text.split("<entry>")[1:]

    ai_terms = [
        "agent", "llm", "language model", "reasoning", "multi-agent",
        "tool use", "skill", "planning", "benchmark", "alignment",
        "reinforcement learning", "rag", "multimodal", "mcp", "coding",
    ]

    for entry in entries:
        title_s = entry.find("<title>") + 7
        title_e = entry.find("</title>")
        title = re.sub(r"\s+", " ", entry[title_s:title_e]).strip() if title_s > 6 and title_e > title_s else ""

        summary_s = entry.find("<summary>") + 9
        summary_e = entry.find("</summary>")
        summary = re.sub(r"\s+", " ", entry[summary_s:summary_e]).strip() if summary_s > 8 and summary_e > summary_s else ""

        link = ""
        link_s = entry.find("<id>")
        if link_s >= 0:
            link_e = entry.find("</id>", link_s)
            link = entry[link_s + 4:link_e].strip()

        authors = []
        rem = entry
        while "<name>" in rem and len(authors) < 4:
            ns = rem.find("<name>") + 6
            ne = rem.find("</name>", ns)
            if ns > 5 and ne > ns:
                authors.append(rem[ns:ne].strip())
                rem = rem[ne + 7:]
            else:
                break

        combined = f"{title} {summary}".lower()
        if title and any(t in combined for t in ai_terms):
            papers.append({
                "title": title,
                "summary": summary[:700],
                "url": link,
                "authors": authors,
            })

        if len(papers) >= MAX_ARXIV_PAPERS:
            break

    return papers


# ---------------------------------------------------------------------------
# 数据源 4：Hacker News 精简补充（高分讨论与评论精华）
# ---------------------------------------------------------------------------

def fetch_hn():
    top_ids = http_get_json("https://hacker-news.firebaseio.com/v0/topstories.json")
    if not top_ids:
        return []

    ai_kw = [
        "ai", "gpt", "llm", "claude", "openai", "anthropic", "deepseek",
        "gemini", "agent", "model", "machine learning", "reasoning",
        "mcp", "skill", "cursor", "codex", "openclaw", "coding assistant",
    ]

    stories = []
    for sid in top_ids[:100]:
        item = http_get_json(f"https://hacker-news.firebaseio.com/v0/item/{sid}.json", timeout=10)
        if not item or item.get("type") != "story" or item.get("score", 0) < 40:
            continue
        title_lower = (item.get("title") or "").lower()
        if any(kw in title_lower for kw in ai_kw):
            story = {
                "title": item.get("title", ""),
                "url": item.get("url", f"https://news.ycombinator.com/item?id={sid}"),
                "hn_url": f"https://news.ycombinator.com/item?id={sid}",
                "score": item.get("score", 0),
                "comments_count": item.get("descendants", 0),
                "top_comments": [],
            }
            comments = []
            for kid_id in (item.get("kids") or [])[:6]:
                c = http_get_json(f"https://hacker-news.firebaseio.com/v0/item/{kid_id}.json", timeout=8)
                if c and c.get("type") == "comment" and c.get("text") and not c.get("deleted"):
                    clean_text = re.sub(r"<[^>]+>", " ", c.get("text", ""))
                    clean_text = re.sub(r"\s+", " ", clean_text).strip()
                    if len(clean_text) > 30:
                        comments.append({"text": clean_text[:350], "by": c.get("by", "匿名")})
                if len(comments) >= 3:
                    break
            story["top_comments"] = comments
            stories.append(story)

        if len(stories) >= MAX_HN_STORIES:
            break

    return sorted(stories, key=lambda s: s["score"], reverse=True)[:MAX_HN_STORIES]


# ---------------------------------------------------------------------------
# 数据源 5：Product Hunt RSS（每日 AI 产品补充）
# ---------------------------------------------------------------------------

def _parse_rss_tag(item_xml, tag):
    start = item_xml.find(f"<{tag}>")
    if start < 0:
        return ""
    content = item_xml[start + len(tag) + 2:]
    end = content.find(f"</{tag}>")
    if end < 0:
        return ""
    val = content[:end].strip()
    val = re.sub(r"<!\[CDATA\[|\]\]>", "", val)
    val = re.sub(r"<[^>]+>", " ", val)
    return re.sub(r"\s+", " ", val).strip()


def fetch_producthunt():
    data = http_get("https://www.producthunt.com/feed")
    if not data:
        return []
    text = data.decode("utf-8", errors="ignore")
    products = []
    ai_kw = [
        "ai", "gpt", "llm", "agent", "machine learning", "chatbot",
        "copilot", "automat", "generative", "neural", "model", "mcp",
    ]
    for item in text.split("<item>")[1:25]:
        title = _parse_rss_tag(item, "title")
        link = _parse_rss_tag(item, "link")
        desc = _parse_rss_tag(item, "description")[:220]
        if title and any(kw in f"{title} {desc}".lower() for kw in ai_kw):
            products.append({"title": title, "url": link, "description": desc})
        if len(products) >= 5:
            break
    return products


def fetch_techcrunch_fallback():
    """仅当 AIHOT 不可用时作为兜底新闻源。"""
    data = http_get("https://techcrunch.com/category/artificial-intelligence/feed/")
    if not data:
        return []
    text = data.decode("utf-8", errors="ignore")
    articles = []
    for item in text.split("<item>")[1:10]:
        title = _parse_rss_tag(item, "title")
        link = _parse_rss_tag(item, "link")
        desc = _parse_rss_tag(item, "description")[:260]
        if title:
            articles.append({"title": title, "url": link, "description": desc})
    return articles


# ---------------------------------------------------------------------------
# DeepSeek 内容生成（AIHOT + 多源融合 Prompt）
# ---------------------------------------------------------------------------

def _fmt_aihot_items(items, limit=8):
    lines = []
    for it in items[:limit]:
        tag = "【AIHOT精选】" if it.get("selected") else ""
        score_str = f"评分:{it['score']}" if it.get("score") else ""
        reason = f"\n  精选理由: {it['reason']}" if it.get("reason") else ""
        lines.append(
            f"- {tag}{it['title']} ({it['source']} {score_str})\n"
            f"  摘要: {it.get('summary', '')[:260]}{reason}\n"
            f"  链接: {it.get('url', '')}"
        )
    return "\n".join(lines)


def generate_content(aihot, github, arxiv, hn, producthunt, techcrunch, api_key):
    api_key = re.sub(r"\s+", "", api_key or "")
    if not api_key:
        log.info("未配置 DEEPSEEK_API_KEY，使用智能兜底模板")
        return _fallback(aihot, github, arxiv, hn, producthunt, techcrunch)

    # 1. AIHOT 实时热点榜
    hot_text = "\n".join(
        f"- [TOP {t['rank']}] {t['title']} (独立信源:{t['source_count']}个, 讨论信号:{t['signal_count']}, 来源:{t['source']})\n"
        f"  链接: {t['url'] or t['aihot_url']}"
        for t in aihot.get("hot_topics", [])[:10]
    )

    # 2. AIHOT 每日要闻
    daily = aihot.get("daily_report") or {}
    daily_lines = []
    lead = daily.get("lead") or {}
    if lead.get("title"):
        daily_lines.append(f"- [头版导读] {lead['title']}: {lead.get('leadParagraph', '')} (链接: {daily.get('url', '')})")
    for it in daily.get("sections_items", [])[:6]:
        daily_lines.append(f"- [{it.get('section','要闻')}] {it['title']} ({it['source']}): {it.get('summary','')[:240]} | {it['url']}")
    for it in daily.get("highlights", [])[:6]:
        daily_lines.append(f"- [亮点] {it['title']} ({it['source']}): {it.get('summary','')[:240]} | {it['url']}")
    daily_text = "\n".join(daily_lines)

    by_cat = aihot.get("by_category") or {}
    selected_text = _fmt_aihot_items(by_cat.get("selected", []), 8)
    industry_text = _fmt_aihot_items(by_cat.get("industry", []), 8)
    opinion_text = _fmt_aihot_items(by_cat.get("opinion", []), 8)
    aihot_paper_text = _fmt_aihot_items(by_cat.get("paper", []), 6)
    product_text = _fmt_aihot_items(by_cat.get("ai-products", []), 6)
    tip_text = _fmt_aihot_items(by_cat.get("tip", []), 6)

    # 3. GitHub 候选项目（重点保留：Trending 涨星榜 + 新星榜 + AIHOT 反哺）
    gh_text = "\n".join(
        f"- {p['name']} (★{p['stars']:,}, {p.get('growth_label', '')}, 建库{p['age_days']}天"
        f"{', AIHOT提及' if p.get('from_aihot') else ''})\n"
        f"  语言: {p['language']} | 标签: {', '.join(p.get('topics', []))}\n"
        f"  简介: {p['description']}"
        f"{(chr(10) + '  README摘录: ' + p['readme_excerpt']) if p.get('readme_excerpt') else ''}\n"
        f"  链接: {p['url']}"
        for p in github
    )

    # 4. arXiv 论文补充
    arxiv_text = "\n".join(
        f"- 《{p['title']}》\n  作者: {', '.join(p['authors'])}\n  摘要: {p['summary'][:360]}\n  链接: {p['url']}"
        for p in arxiv
    )

    # 5. HN 讨论补充
    hn_lines = []
    for s in hn:
        block = f"- 《{s['title']}》(热度:{s['score']}, {s['comments_count']}评论) | {s['url']} (讨论:{s['hn_url']})"
        for c in s.get("top_comments", [])[:2]:
            block += f"\n    评论[@{c['by']}]: {c['text'][:180]}"
        hn_lines.append(block)
    hn_text = "\n".join(hn_lines)

    # 6. Product Hunt / TechCrunch 补充
    ph_text = "\n".join(f"- {p['title']}: {p['description'][:140]} | {p['url']}" for p in producthunt)
    tc_text = "\n".join(f"- {a['title']}: {a['description'][:160]} | {a['url']}" for a in techcrunch)

    prompt = f"""你是一位懂技术、懂产品、接地气的 AI 行业首席编辑，正在为中文读者编写今天的《AI 日报》。
你的读者对 AI 前沿动态、Agent/Skill 开源生态和商业落地高度感兴趣，但每天只有 5 分钟阅读时间。

以下是今天从 AIHOT（aihot.news 多源聚簇热度平台）以及 GitHub / arXiv / HN / Product Hunt 采集到的真实一手数据：

=== 1. AIHOT 实时热点榜（按全网独立信源与讨论热度排序，极高参考价值） ===
{hot_text or "（无数据）"}

=== 2. AIHOT 每日要闻 ===
{daily_text or "（无数据）"}

=== 3. AIHOT 24h 精选与行业/模型重磅 ===
{selected_text or industry_text or "（无数据）"}
{industry_text if selected_text else ""}

=== 4. AIHOT 大佬观点 & 社区深度声音 ===
{opinion_text or "（无数据）"}

=== 5. AIHOT 论文与前沿研究 ===
{aihot_paper_text or "（无数据）"}

=== 6. AIHOT 产品发布 & 实战工作流 ===
{product_text or "（无数据）"}
{tip_text}

=== 7. GitHub 热门 Agent / Skill / MCP / AI 工具候选（★重点板块） ===
{gh_text or "（无数据）"}

=== 8. arXiv 最新 AI 论文补充 ===
{arxiv_text or "（无数据）"}

=== 9. Hacker News 热议与评论补充 ===
{hn_text or "（无数据）"}

=== 10. Product Hunt 今日 AI 产品补充 ===
{ph_text or "（无数据）"}
{("=== TechCrunch 兜底新闻 ===\n" + tc_text) if tc_text else ""}

请严格按以下 JSON 格式生成今日日报（共 6 大板块）：

{{
  "headline": "一句话概括今天 AI 圈最值得记住的大事（16-28字，信息密度高、不空泛）",

  "top_stories": [
    {{
      "title": "中文标题（简洁有力，15-26字）",
      "summary": "180-260字深度解读。必须包含：1) 发生了什么核心事实 2) 为什么这件事重要/背后博弈 3) 对开发者或 AI 使用者意味着什么。像懂行的朋友聊天，不要官方通稿腔。",
      "source": "真实来源名（如 AIHOT / TechCrunch、AIHOT / MiniMax 公众号等）",
      "url": "必须使用原始数据中给出的真实链接",
      "importance": "high 或 medium"
    }}
  ],

  "notable_voices": [
    {{
      "who": "真实人名与身份（如 Demis Hassabis, Google DeepMind CEO；或 Simon Willison；若取自 HN 则写 HN 用户 @xxx）",
      "said": "100-150字总结其核心观点、背景原因以及带来的启发或争议。必须严格基于上述真实数据，绝不编造。",
      "source_url": "原始数据中的真实链接"
    }}
  ],

  "papers": [
    {{
      "title": "论文或研究报告标题（英文论文保留英文原标题，中文报告用中文标题）",
      "plain_explain": "140-200字大白话解读：1) 解决什么问题 2) 核心做法（多用生活化类比）3) 关键数字或发现 4) 对行业意味着什么。",
      "why_care": "一句话说明「这对普通开发者/AI用户为什么重要」",
      "url": "原始数据中的真实链接"
    }}
  ],

  "github_picks": [
    {{
      "name": "owner/repo（必须与 GitHub 候选列表完全一致）",
      "summary": "110-180字中文推荐语，开头一句话直接讲清楚「这个 Skill/Agent 是干嘛用的」，再说明核心玩法与适用人群。",
      "stars": 1234,
      "growth_label": "照抄候选列表中的涨星标签（如 🔥今日 +819★）",
      "url": "https://github.com/owner/repo",
      "is_new": true,
      "tags": ["Agent", "Skill"]
    }}
  ],

  "landing_signals": [
    {{
      "title": "中文标题（突出具体产品/公司/商业动作）",
      "content": "100-150字：谁做了什么 AI 产品/商业落地/降本增效实战、关键数据或商业模式亮点是什么。必须基于 AIHOT 产品/实战/行业数据或 Product Hunt 真实数据。",
      "url": "原始数据中的真实链接"
    }}
  ],

  "trends": [
    "趋势一（90-140字）：结合今天的具体事件/数据给出明确判断，拒绝正确但废话的套话。",
    "趋势二（90-140字）：同上。",
    "趋势三（90-140字）：同上。"
  ]
}}

编排硬性要求：
1. top_stories 选 3 条（优先从 AIHOT 实时热点榜 + AIHOT 每日要闻中挑选，覆盖不同事件，不要重复）。
2. notable_voices 选 2-3 条（优先 AIHOT 大佬观点，其次 HN 精华评论）。
3. papers 选 1-2 篇（优先 AIHOT 精选高影响研究/安全报告，搭配 arXiv 最前沿 Agent/LLM 论文）。
4. github_picks 选 3-5 个（★读者最喜欢的板块！优先挑选近期新星、Skill、Agent、MCP、Claude Code/Codex 工具类仓库，尽量避免全是老生常谈的旧框架；stars 和 url 必须严格照抄候选列表）。
5. landing_signals 选 1-2 条（优先真实产品发布、真实工作流落地、真实营收/算力/定价数据）。
6. trends 固定 3 条。
7. 各板块之间不要重复报道同一条事件（例如已入选「今日必知」的条目，不要再重复放进「值得读的论文」或「落地风向标」）。
8. 所有链接必须来自输入数据，严禁虚构链接或虚构人物言论。输出纯 JSON，不要 markdown 代码块。"""

    api_base = (os.environ.get("LLM_API_BASE") or "https://api.deepseek.com/v1").strip().rstrip("/")
    model_name = (os.environ.get("LLM_MODEL") or "deepseek-chat").strip()

    try:
        payload = {
            "model": model_name,
            "max_tokens": 6000,
            "temperature": 0.6,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": "你是专业 AI 行业分析师与技术编辑，严格输出合法 JSON 对象，不要包含 markdown 代码块标记。"},
                {"role": "user", "content": prompt},
            ],
        }
        result = http_post_json(
            f"{api_base}/chat/completions",
            payload,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=180,
        )
        text = result["choices"][0]["message"]["content"].strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[1] if "\n" in text else text[3:]
        if text.endswith("```"):
            text = text[:-3]
        parsed = json.loads(text.strip())
        # 补齐 LLM 可能漏掉的 growth_label
        gh_meta = {p["name"].lower(): p for p in github}
        for g in parsed.get("github_picks", []):
            meta = gh_meta.get((g.get("name") or "").lower())
            if meta and not g.get("growth_label"):
                g["growth_label"] = meta.get("growth_label", "")
        log.info("DeepSeek 内容生成成功")
        return parsed
    except HTTPError as e:
        err_body = ""
        try:
            err_body = e.read().decode("utf-8", errors="ignore")[:300]
        except Exception:
            pass
        log.warning(f"LLM HTTP 错误 {e.code}，切换兜底模板: {err_body or e}")
        return _fallback(aihot, github, arxiv, hn, producthunt, techcrunch)
    except Exception as e:
        log.warning(f"LLM 生成失败，切换兜底模板: {e}")
        return _fallback(aihot, github, arxiv, hn, producthunt, techcrunch)


def _fallback(aihot, github, arxiv, hn, producthunt, techcrunch):
    """无 LLM 或调用异常时的中文优先智能兜底（优先使用 AIHOT 自带中文标题与摘要）。"""
    by_cat = aihot.get("by_category") or {}
    daily = aihot.get("daily_report") or {}
    hot_topics = aihot.get("hot_topics") or []

    # 1. 今日必知
    top_stories = []
    seen_titles = set()
    for it in (daily.get("highlights") or []) + (daily.get("sections_items") or []) + (by_cat.get("selected") or []):
        title = it.get("title", "")
        if title and title not in seen_titles:
            seen_titles.add(title)
            top_stories.append({
                "title": title,
                "summary": it.get("summary") or "来自 AIHOT 今日精选热点，点击原文查看详情。",
                "source": f"AIHOT · {it.get('source', '')}".rstrip(" ·"),
                "url": it.get("url") or it.get("aihot_url", ""),
                "importance": "high" if len(top_stories) == 0 else "medium",
            })
        if len(top_stories) >= 3:
            break
    if len(top_stories) < 3:
        for t in hot_topics:
            if t["title"] not in seen_titles:
                seen_titles.add(t["title"])
                top_stories.append({
                    "title": t["title"],
                    "summary": f"AIHOT 实时热点榜第 {t['rank']} 名，已被 {t['source_count']} 个独立信源报道，累计 {t['signal_count']} 条讨论信号。",
                    "source": f"AIHOT · {t['source']}",
                    "url": t["url"] or t["aihot_url"],
                    "importance": "high" if t["rank"] <= 2 else "medium",
                })
            if len(top_stories) >= 3:
                break
    if not top_stories:
        for s in hn[:3]:
            top_stories.append({
                "title": s["title"],
                "summary": f"Hacker News 热议话题，{s['score']} 分，{s['comments_count']} 条评论。",
                "source": "Hacker News",
                "url": s["url"],
                "importance": "medium",
            })

    # 2. 大佬说了啥
    voices = []
    for it in by_cat.get("opinion", [])[:3]:
        voices.append({
            "who": it.get("source", "AI 行业观点"),
            "said": it.get("summary") or it.get("title", ""),
            "source_url": it.get("url") or it.get("aihot_url", ""),
        })

    # 3. 论文（跳过已在今日必知中出现的条目）
    papers = []
    for it in by_cat.get("paper", []):
        if it.get("title", "") in seen_titles:
            continue
        papers.append({
            "title": it.get("title", ""),
            "plain_explain": it.get("summary") or "来自 AIHOT 精选论文与前沿研究。",
            "why_care": it.get("reason") or "AIHOT 高分推荐，值得关注其能力边界与实践启示。",
            "url": it.get("url") or it.get("aihot_url", ""),
        })
        if len(papers) >= 2:
            break
    if len(papers) < 2:
        for p in arxiv[: 2 - len(papers)]:
            papers.append({
                "title": p["title"],
                "plain_explain": translate_to_zh(p["summary"][:320]),
                "why_care": "arXiv 最新 AI / Agent 前沿研究。",
                "url": p["url"],
            })

    # 4. GitHub 时下最热 / 涨星最快 Agent & Skill 项目（自动中文简介 + README 补全）
    gh_picks = []
    for p in github[:5]:
        raw_desc = p.get("description", "")
        excerpt = p.get("readme_excerpt", "")
        if excerpt and (len(raw_desc) < 45 or raw_desc == "暂无描述"):
            base_text = excerpt
        else:
            base_text = raw_desc
        zh_desc = translate_to_zh(base_text)
        lang = p.get("language")
        lang_suffix = f"（{lang}）" if lang and lang != "未知" else ""
        gh_picks.append({
            "name": p["name"],
            "summary": f"{zh_desc}{lang_suffix}",
            "stars": p["stars"],
            "growth_label": p.get("growth_label", ""),
            "url": p["url"],
            "is_new": p.get("is_new", False),
            "tags": p.get("topics", [])[:4] or ([lang] if lang and lang != "未知" else ["Agent", "Skill"]),
        })

    # 5. 落地风向标
    landing = []
    for it in (by_cat.get("ai-products", []) + by_cat.get("tip", []))[:2]:
        landing.append({
            "title": it.get("title", ""),
            "content": it.get("summary") or it.get("title", ""),
            "url": it.get("url") or it.get("aihot_url", ""),
        })
    if len(landing) < 2:
        for p in (producthunt + techcrunch)[: 2 - len(landing)]:
            landing.append({
                "title": translate_to_zh(p["title"]),
                "content": translate_to_zh(p.get("description", "")),
                "url": p.get("url", ""),
            })

    raw_headline = (daily.get("lead") or {}).get("title") or (top_stories[0]["title"] if top_stories else "AI 生态持续高速演进")
    headline = raw_headline[:50] + "…" if len(raw_headline) > 50 else raw_headline
    return {
        "headline": headline,
        "top_stories": top_stories,
        "notable_voices": voices,
        "papers": papers,
        "github_picks": gh_picks,
        "landing_signals": landing,
        "trends": [
            "头部模型厂商在智能体自主编排与推理能力上持续突破，长程任务成为竞争焦点。",
            "开源 Agent / Skill / MCP 工具链快速普及，个人开发者构建自动化工作流门槛大幅下降。",
            "AI 基础设施、安全治理与商业化成本效率正成为行业关注的新核心。",
        ],
    }


# ---------------------------------------------------------------------------
# 网页渲染（完整 6 大板块卡片页 + 暗色模式 + AIHOT 溯源）
# ---------------------------------------------------------------------------

def render_webpage(content, archive_dates=None):
    now = datetime.now(CN_TZ)
    date_str = now.strftime("%Y年%m月%d日")
    weekdays = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
    weekday = weekdays[now.weekday()]

    headline = html_escape(content.get("headline", ""))
    top_stories = content.get("top_stories", [])
    voices = content.get("notable_voices", [])
    papers = content.get("papers", [])
    gh_picks = content.get("github_picks", [])
    landing = content.get("landing_signals", [])
    trends = content.get("trends", [])

    def card(inner, url=None, extra_class=""):
        safe_url = url if isinstance(url, str) and url.startswith(("http://", "https://")) else ""
        tag = "a" if safe_url else "div"
        href = f' href="{html_escape(safe_url)}" target="_blank" rel="noopener noreferrer"' if safe_url else ""
        return f'<{tag}{href} class="card {extra_class}">{inner}</{tag}>'

    # 1. 今日必知
    stories_html = ""
    for s in top_stories[:3]:
        imp = "imp-high" if s.get("importance") == "high" else "imp-med"
        imp_label = "重要" if s.get("importance") == "high" else "关注"
        stories_html += card(
            f'''
          <div class="ch"><span class="ct">{html_escape(s.get("title", ""))}</span><span class="badge {imp}">{imp_label}</span></div>
          <p class="cd">{html_escape(s.get("summary", ""))}</p>
          <span class="cs">来源：{html_escape(s.get("source", ""))} · <span class="link-hint">点击查看原文 →</span></span>
        ''',
            s.get("url"),
        )

    # 2. 大佬说了啥
    voices_html = ""
    for v in voices[:3]:
        voices_html += card(
            f'''
          <div class="voice-who">{html_escape(v.get("who", ""))}</div>
          <p class="cd">{html_escape(v.get("said", ""))}</p>
          <span class="cs"><span class="link-hint">查看原帖/出处 →</span></span>
        ''',
            v.get("source_url"),
        )

    # 3. 值得读的论文
    papers_html = ""
    for p in papers[:3]:
        papers_html += card(
            f'''
          <div class="paper-title">{html_escape(p.get("title", ""))}</div>
          <p class="cd">{html_escape(p.get("plain_explain", ""))}</p>
          <div class="paper-why">💡 {html_escape(p.get("why_care", ""))}</div>
        ''',
            p.get("url"),
        )

    # 4. 热门开源项目（GitHub Agent / Skill / MCP / 工具）
    github_html = ""
    for g in gh_picks[:5]:
        growth = g.get("growth_label", "")
        if growth:
            badge_cls = "imp-high" if "今日" in growth else "imp-new"
            badge = f'<span class="badge {badge_cls}">{html_escape(growth)}</span>'
        elif g.get("is_new"):
            badge = '<span class="badge imp-new">近期新星</span>'
        else:
            badge = ""
        try:
            stars = f"{int(g.get('stars', 0)):,}"
        except (ValueError, TypeError):
            stars = str(g.get("stars", 0))
        tags = "".join(f'<span class="tag">{html_escape(str(t))}</span>' for t in (g.get("tags") or [])[:4])
        github_html += card(
            f'''
          <div class="ch"><span class="ct">{html_escape(g.get("name", ""))}</span>{badge}</div>
          <p class="cd">{html_escape(g.get("summary", ""))}</p>
          <div class="cm"><span>★ {stars}</span><span class="link-hint">GitHub →</span></div>
          <div class="tags">{tags}</div>
        ''',
            g.get("url"),
        )

    # 5. 落地风向标
    landing_html = ""
    for l in landing[:3]:
        landing_html += card(
            f'''
          <div class="ct">{html_escape(l.get("title", ""))}</div>
          <p class="cd">{html_escape(l.get("content", ""))}</p>
        ''',
            l.get("url"),
            "landing-card",
        )

    # 6. 趋势洞察
    trends_html = ""
    for i, t in enumerate(trends[:3]):
        trends_html += f'<div class="trend-item"><span class="trend-num">{i + 1}</span><p>{html_escape(str(t))}</p></div>'

    archive_html = ""
    if archive_dates:
        links = " · ".join(
            f'<a href="{html_escape(d)}.html" class="arch-link">{html_escape(d)}</a>'
            for d in archive_dates[:7]
        )
        archive_html = f'<div class="archive">往期归档：{links}</div>'

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1.0,maximum-scale=1.0">
<title>AI 日报 · {date_str}</title>
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','Noto Sans SC','PingFang SC','Hiragino Sans GB',sans-serif;background:#fafaf9;color:#1c1917;line-height:1.6;-webkit-font-smoothing:antialiased;-webkit-text-size-adjust:100%}}
.container{{max-width:660px;margin:0 auto;padding:12px 16px 28px}}
.header{{padding:16px 0 12px}}
.date{{font-size:12px;color:#78716c;letter-spacing:.4px;display:flex;justify-content:space-between;align-items:center}}
.pill{{font-size:10px;background:#eef2ff;color:#4338ca;padding:2px 8px;border-radius:999px;font-weight:600}}
h1{{font-size:22px;font-weight:700;margin:4px 0}}
.headline{{font-size:14px;padding:10px 12px;background:#fef3c7;border-radius:8px;color:#92400e;font-weight:500;margin:8px 0 0}}
.section{{margin:22px 0 0}}
.st{{font-size:15px;font-weight:600;margin:0 0 10px;display:flex;align-items:center;gap:6px}}
.si{{width:22px;height:22px;border-radius:5px;display:flex;align-items:center;justify-content:center;font-size:12px;color:#fff;flex-shrink:0}}
.card{{display:block;background:#fff;border:1px solid #e7e5e4;border-radius:10px;padding:12px 14px;margin:0 0 10px;text-decoration:none;color:inherit;transition:border-color .15s,transform .15s}}
.card:hover{{border-color:#a8a29e}}
.ch{{display:flex;justify-content:space-between;align-items:flex-start;gap:6px}}
.ct{{font-size:14px;font-weight:600;color:#1c1917;line-height:1.45}}
.badge{{font-size:10px;padding:2px 6px;border-radius:4px;white-space:nowrap;font-weight:600;flex-shrink:0}}
.imp-high{{background:#fee2e2;color:#dc2626}}
.imp-med{{background:#fef3c7;color:#d97706}}
.imp-new{{background:#dcfce7;color:#166534}}
.cd{{font-size:13px;color:#44403c;margin:6px 0;line-height:1.7}}
.cs{{font-size:11px;color:#a8a29e}}
.link-hint{{color:#2563eb}}
.cm{{display:flex;justify-content:space-between;font-size:12px;color:#78716c;margin:6px 0 0}}
.voice-who{{font-size:13px;font-weight:600;color:#7c3aed}}
.paper-title{{font-size:13px;font-weight:600;color:#0f172a;line-height:1.45}}
.paper-why{{font-size:12px;color:#0369a1;background:#e0f2fe;padding:6px 8px;border-radius:6px;margin:6px 0 0;line-height:1.5}}
.tags{{display:flex;flex-wrap:wrap;gap:4px;margin:6px 0 0}}
.tag{{font-size:10px;padding:2px 6px;border-radius:4px;background:#f5f5f4;color:#57534e}}
.landing-card{{background:#fffbeb;border-color:#fde68a}}
.trend-item{{display:flex;gap:10px;align-items:flex-start;padding:8px 0;border-bottom:1px solid #f5f5f4}}
.trend-item:last-child{{border-bottom:none}}
.trend-num{{width:22px;height:22px;border-radius:50%;background:#e7e5e4;display:flex;align-items:center;justify-content:center;font-size:11px;font-weight:600;color:#57534e;flex-shrink:0}}
.trend-item p{{font-size:13px;color:#44403c;line-height:1.65}}
.archive{{margin:20px 0 0;padding:10px 12px;background:#f5f5f4;border-radius:8px;font-size:11px;color:#78716c;line-height:1.8}}
.arch-link{{color:#44403c;text-decoration:none}}
.arch-link:hover{{text-decoration:underline}}
.footer{{text-align:center;padding:20px 0 8px;font-size:11px;color:#a8a29e;line-height:1.8}}
.footer a{{color:#78716c;text-decoration:none}}
.footer a:hover{{text-decoration:underline}}
@media(prefers-color-scheme:dark){{
body{{background:#1c1917;color:#e7e5e4}}
.pill{{background:#312e81;color:#c7d2fe}}
.card{{background:#292524;border-color:#44403c}}
.card:hover{{border-color:#78716c}}
.ct,.paper-title{{color:#f5f5f4}}
.cd{{color:#d6d3d1}}
.headline{{background:#451a03;color:#fbbf24}}
.landing-card{{background:#422006;border-color:#92400e}}
.tag{{background:#1c1917;color:#a8a29e}}
.trend-num{{background:#44403c;color:#d6d3d1}}
.trend-item{{border-color:#292524}}
.trend-item p{{color:#d6d3d1}}
.paper-why{{background:#0c4a6e;color:#7dd3fc}}
.voice-who{{color:#a78bfa}}
.archive{{background:#292524;color:#a8a29e}}
.arch-link{{color:#d6d3d1}}
.link-hint{{color:#60a5fa}}
}}
</style>
</head>
<body>
<div class="container">
  <div class="header">
    <div class="date"><span>{date_str} · {weekday}</span><span class="pill">AIHOT 融合增强版</span></div>
    <h1>AI 日报</h1>
    <div class="headline">💡 {headline}</div>
  </div>

  {"<div class='section'><div class='st'><span class='si' style='background:#dc2626'>!</span>今日必知</div>" + stories_html + "</div>" if stories_html else ""}
  {"<div class='section'><div class='st'><span class='si' style='background:#7c3aed'>&#x1f4ac;</span>大佬说了啥</div>" + voices_html + "</div>" if voices_html else ""}
  {"<div class='section'><div class='st'><span class='si' style='background:#0369a1'>&#x1f4c4;</span>值得读的论文</div>" + papers_html + "</div>" if papers_html else ""}
  {"<div class='section'><div class='st'><span class='si' style='background:#059669'>&#x2605;</span>热门开源项目（Agent / Skill / 工具）</div>" + github_html + "</div>" if github_html else ""}
  {"<div class='section'><div class='st'><span class='si' style='background:#d97706'>&#x1f4e1;</span>落地风向标</div>" + landing_html + "</div>" if landing_html else ""}
  {"<div class='section'><div class='st'><span class='si' style='background:#57534e'>&#x2192;</span>趋势洞察</div>" + trends_html + "</div>" if trends_html else ""}

  {archive_html}

  <div class="footer">
    数据来源：<a href="https://aihot.news" target="_blank" rel="noopener noreferrer">AIHOT (aihot.news)</a> / GitHub / arXiv / HN / Product Hunt<br>
    由 DeepSeek + GitHub Actions 自动生成并推送至飞书
  </div>
</div>
</body>
</html>"""


# ---------------------------------------------------------------------------
# 飞书机器人推送（支持 1. 群自定义机器人 Webhook + 可选加签  2. 自建应用机器人）
# ---------------------------------------------------------------------------

def _esc_md(text):
    """转义飞书 lark_md 中容易破坏链接/排版的字符。"""
    return str(text or "").replace("\r", " ").replace("\n", " ").strip()


def build_feishu_card(content, page_url=""):
    now = datetime.now(CN_TZ)
    date_str = now.strftime("%m月%d日")
    weekdays = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
    weekday = weekdays[now.weekday()]
    headline = _esc_md(content.get("headline", "今日 AI 精选热点速递"))

    elements = [
        {
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": f"💡 **今日头条**：{headline}",
            },
        },
        {"tag": "hr"},
    ]

    # 板块 1：今日必知
    stories = content.get("top_stories", [])[:3]
    if stories:
        lines = ["🔥 **今日必知**"]
        for s in stories:
            imp = "🔴" if s.get("importance") == "high" else "🟡"
            title = _esc_md(s.get("title", ""))
            url = s.get("url", "")
            title_md = f"[{title}]({url})" if url.startswith(("http://", "https://")) else f"**{title}**"
            summary = _esc_md(s.get("summary", ""))
            if len(summary) > 95:
                summary = summary[:95] + "…"
            lines.append(f"{imp} **{title_md}**\n{summary}")
        elements.append({"tag": "div", "text": {"tag": "lark_md", "content": "\n\n".join(lines)}})
        elements.append({"tag": "hr"})

    # 板块 2：热门开源项目（Agent / Skill / 工具，重点在飞书卡片中用中文讲清用途与涨星速度）
    gh_picks = content.get("github_picks", [])[:5]
    if gh_picks:
        lines = ["⭐ **热门 Skill / Agent 开源项目（涨星飙升榜）**"]
        for g in gh_picks:
            name = _esc_md(g.get("name", ""))
            url = g.get("url", "")
            try:
                stars = f"{int(g.get('stars', 0)):,}"
            except (ValueError, TypeError):
                stars = str(g.get("stars", 0))
            growth = _esc_md(g.get("growth_label", ""))
            meta = f"★ {stars} · {growth}" if growth else (f"★ {stars} · 新星" if g.get("is_new") else f"★ {stars}")
            summary = _esc_md(g.get("summary", ""))
            if len(summary) > 115:
                summary = summary[:115] + "…"
            name_md = f"[{name}]({url})" if url.startswith(("http://", "https://")) else name
            lines.append(f"• **{name_md}**（{meta}）\n  {summary}")
        elements.append({"tag": "div", "text": {"tag": "lark_md", "content": "\n\n".join(lines)}})
        elements.append({"tag": "hr"})

    # 板块 3：大佬观点 / 论文 / 落地风向标 速览
    highlights = []
    voices = content.get("notable_voices", [])
    if voices:
        v = voices[0]
        said = _esc_md(v.get("said", ""))
        if len(said) > 65:
            said = said[:65] + "…"
        highlights.append(f"💬 **大佬观点**：{_esc_md(v.get('who', ''))} —— {said}")

    papers = content.get("papers", [])
    if papers:
        p = papers[0]
        why = _esc_md(p.get("why_care", "") or p.get("plain_explain", ""))
        if len(why) > 65:
            why = why[:65] + "…"
        highlights.append(f"📄 **值得读的论文**：{_esc_md(p.get('title', ''))} —— {why}")

    landing = content.get("landing_signals", [])
    if landing:
        l = landing[0]
        highlights.append(f"📡 **落地风向标**：{_esc_md(l.get('title', ''))}")

    if highlights:
        elements.append({"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(highlights)}})

    # 操作按钮
    actions = []
    if page_url and page_url.startswith(("http://", "https://")):
        actions.append({
            "tag": "button",
            "text": {"tag": "plain_text", "content": "📖 查看完整网页日报（6大板块）"},
            "type": "primary",
            "url": page_url,
        })
    actions.append({
        "tag": "button",
        "text": {"tag": "plain_text", "content": "🌐 打开 AIHOT 原站"},
        "type": "default",
        "url": AIHOT_BASE_URL,
    })
    elements.append({"tag": "action", "actions": actions})

    elements.append({
        "tag": "note",
        "elements": [
            {
                "tag": "plain_text",
                "content": "数据融合：AIHOT (aihot.news) + GitHub + arXiv + HN + Product Hunt",
            }
        ],
    })

    return {
        "config": {"wide_screen_mode": True, "enable_forward": True},
        "header": {
            "template": "indigo",
            "title": {
                "tag": "plain_text",
                "content": f"🤖 AI 日报 · {date_str} ({weekday})",
            },
        },
        "elements": elements,
    }


def _feishu_webhook_sign(timestamp, secret):
    string_to_sign = f"{timestamp}\n{secret}"
    hmac_code = hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
    return base64.b64encode(hmac_code).decode("utf-8")


def send_feishu_webhook(card, webhook_url, webhook_secret=None):
    payload = {"msg_type": "interactive", "card": card}
    if webhook_secret:
        ts = str(int(time.time()))
        payload["timestamp"] = ts
        payload["sign"] = _feishu_webhook_sign(ts, webhook_secret)
    try:
        result = http_post_json(webhook_url, payload, timeout=15)
        if result.get("code") == 0 or result.get("StatusCode") == 0:
            log.info("飞书 Webhook 卡片推送成功")
            return True
        log.warning(f"飞书 Webhook 返回异常: {result}")
    except Exception as e:
        log.warning(f"飞书 Webhook 推送失败: {e}")
    return False


def _guess_receive_id_type(receive_id, configured_type=None):
    if configured_type:
        return configured_type.strip()
    if receive_id.startswith("oc_"):
        return "chat_id"
    if receive_id.startswith("ou_"):
        return "open_id"
    if receive_id.startswith("on_"):
        return "union_id"
    if "@" in receive_id:
        return "email"
    return "user_id"


def send_feishu_app(card, app_id, app_secret, receive_id, receive_id_type=None):
    try:
        token_resp = http_post_json(
            "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
            {"app_id": app_id, "app_secret": app_secret},
            timeout=15,
        )
        token = token_resp.get("tenant_access_token")
        if not token:
            log.warning(f"获取飞书 tenant_access_token 失败: {token_resp}")
            return False

        id_type = _guess_receive_id_type(receive_id, receive_id_type)
        msg_url = f"https://open.feishu.cn/open-apis/im/v1/messages?receive_id_type={quote(id_type)}"
        resp = http_post_json(
            msg_url,
            {
                "receive_id": receive_id,
                "msg_type": "interactive",
                "content": json.dumps(card, ensure_ascii=False),
            },
            headers={"Authorization": f"Bearer {token}"},
            timeout=15,
        )
        if resp.get("code") == 0:
            log.info(f"飞书自建应用机器人推送成功 ({id_type})")
            return True
        log.warning(f"飞书自建应用机器人返回异常: {resp}")
    except Exception as e:
        log.warning(f"飞书自建应用机器人推送失败: {e}")
    return False


def send_feishu(content, page_url):
    webhook_url = os.environ.get("FEISHU_WEBHOOK_URL", "").strip()
    webhook_secret = os.environ.get("FEISHU_WEBHOOK_SECRET", "").strip()
    app_id = os.environ.get("FEISHU_APP_ID", "").strip()
    app_secret = os.environ.get("FEISHU_APP_SECRET", "").strip()
    receive_id = os.environ.get("FEISHU_RECEIVE_ID", "").strip()
    receive_id_type = os.environ.get("FEISHU_RECEIVE_ID_TYPE", "").strip()
    extra_receive_ids = list(dict.fromkeys(rid.strip() for rid in os.environ.get("FEISHU_EXTRA_RECEIVE_IDS", "").split(",") if rid.strip() and rid.strip() != receive_id))

    if not webhook_url and not (app_id and app_secret and (receive_id or extra_receive_ids)):
        log.info("未配置飞书机器人（FEISHU_WEBHOOK_URL 或 FEISHU_APP_ID/SECRET/RECEIVE_ID），跳过飞书推送")
        return False

    card = build_feishu_card(content, page_url)
    sent = False
    if webhook_url:
        sent = send_feishu_webhook(card, webhook_url, webhook_secret or None) or sent
    if app_id and app_secret and receive_id:
        sent = send_feishu_app(card, app_id, app_secret, receive_id, receive_id_type or None) or sent
    if app_id and app_secret:
        for extra_receive_id in extra_receive_ids:
            sent = send_feishu_app(card, app_id, app_secret, extra_receive_id) or sent
    return sent


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def list_recent_archives(docs_dir, current_date_slug):
    dates = []
    if docs_dir.exists():
        for p in sorted(docs_dir.glob("20*.html"), reverse=True):
            if p.stem != current_date_slug:
                dates.append(p.stem)
    return dates[:7]


def main():
    parser = argparse.ArgumentParser(description="AI 日报 v4（AIHOT 融合增强版 + 飞书推送）")
    parser.add_argument("--dry-run", action="store_true", help="仅采集数据并渲染网页/卡片预览，不发送飞书")
    parser.add_argument("--output-dir", default="docs", help="输出网页目录（默认 docs）")
    args = parser.parse_args()

    log.info("=" * 60)
    log.info("AI 日报 v4（AIHOT 融合增强版）—— 开始生成")
    log.info("=" * 60)

    gh_token = (os.environ.get("GITHUB_TOKEN") or "").strip()
    deepseek_key = (os.environ.get("DEEPSEEK_API_KEY") or "").strip()
    pages_url = (os.environ.get("PAGES_URL") or "").strip()

    # 1. 采集 AIHOT
    log.info("📡 AIHOT (aihot.news) ...")
    aihot = fetch_aihot()
    log.info(
        f"   热点榜 {len(aihot['hot_topics'])} 条 | 24h 动态 {aihot['all_items_count']} 条"
        f" | 提及 GitHub 仓库 {len(aihot['mentioned_github_repos'])} 个"
    )

    # 2. 采集 GitHub 热门 Agent / Skill / MCP 项目（重点保留并增强）
    log.info("📡 GitHub（Agent / Skill / MCP 开源项目）...")
    github = fetch_github(gh_token, extra_repos=aihot.get("mentioned_github_repos"))
    log.info(f"   {len(github)} 个候选项目")

    # 3. 采集 arXiv 论文补充
    log.info("📡 arXiv 论文补充 ...")
    arxiv = fetch_arxiv()
    log.info(f"   {len(arxiv)} 篇论文")

    # 4. 采集 Hacker News 讨论补充
    log.info("📡 Hacker News 讨论补充 ...")
    hn = fetch_hn()
    log.info(f"   {len(hn)} 条话题")

    # 5. 采集 Product Hunt 产品补充
    log.info("📡 Product Hunt 补充 ...")
    producthunt = fetch_producthunt()
    log.info(f"   {len(producthunt)} 个 AI 产品")

    # 6. 仅当 AIHOT 不可用时启用 TechCrunch 兜底
    techcrunch = []
    if not aihot.get("ok"):
        log.info("📡 AIHOT 暂不可用，启用 TechCrunch 兜底 ...")
        techcrunch = fetch_techcrunch_fallback()
        log.info(f"   {len(techcrunch)} 条新闻")

    # 7. 生成日报内容
    log.info("🤖 DeepSeek 生成融合日报 ...")
    content = generate_content(aihot, github, arxiv, hn, producthunt, techcrunch, deepseek_key)

    # 8. 渲染网页
    log.info("🎨 渲染网页 ...")
    now = datetime.now(CN_TZ)
    date_slug = now.strftime("%Y-%m-%d")
    docs = Path(args.output_dir)
    docs.mkdir(parents=True, exist_ok=True)
    archive_dates = list_recent_archives(docs, date_slug)
    html = render_webpage(content, archive_dates=archive_dates)

    (docs / f"{date_slug}.html").write_text(html, encoding="utf-8")
    (docs / "index.html").write_text(html, encoding="utf-8")

    page_url = f"{pages_url.rstrip('/')}/{date_slug}.html" if pages_url else ""

    if args.dry_run:
        card_preview = build_feishu_card(content, page_url or "https://example.github.io/agent-daily-report")
        log.info("🧪 Dry-run 模式：跳过飞书推送")
        log.info(f"   标题: {content.get('headline', '')}")
        log.info(f"   今日必知: {len(content.get('top_stories', []))} 条 | 大佬观点: {len(content.get('notable_voices', []))} 条")
        log.info(f"   论文: {len(content.get('papers', []))} 篇 | GitHub 项目: {len(content.get('github_picks', []))} 个")
        log.info(f"   落地风向标: {len(content.get('landing_signals', []))} 条 | 趋势: {len(content.get('trends', []))} 条")
        log.info(f"   飞书卡片元素数: {len(card_preview.get('elements', []))}")
    else:
        log.info("🪽 推送飞书机器人 ...")
        send_feishu(content, page_url)

    log.info("=" * 60)
    log.info("完成！")
    log.info("=" * 60)


if __name__ == "__main__":
    main()
