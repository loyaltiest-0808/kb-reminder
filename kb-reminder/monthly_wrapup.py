#!/usr/bin/env python3
"""
月度回顾脚本（v4.0 — 本地索引月度深度回顾）
==============================================
改造说明（2026-07-27）：
  - 不再依赖 outputs/evaluation_*.json（每日盘点产物，已不可用）
  - 改为从 kb_index.json 全量统计 + 随机抽样深度回顾
  - 使用 append_doc 追加而非 push_note 覆盖（避免冲掉周回顾内容）
  - 修正笔记创建加入 folder_id，确保创建在「月分析归档」笔记本内

架构定位：
  每日盘点（daily_inventory.py） → 增量处理，新入库才出卡片
  周度回顾（weekly_wrapup.py）   → 每周10条随机回顾
  月度回顾（monthly_wrapup.py）  → 每月全库统计 + 15条深度回顾 + 月度趋势

数据源：
  - kb_index.json：全库研报索引（v1.1，253条）
  - reviewed_titles.json：各周已回顾标题记录（周回顾累积写入）
  - scoring.py：本地五维评分（无需API）
"""
import os
import json
import random
import sys
from datetime import datetime, timedelta
from statistics import mean, median
from urllib import request as urllib_request

from scoring import score_one, render_score_card, extract_keywords, extract_summary
from note_api import append_doc, list_notes
from config.constants import FOLDER_MONTHLY_ARCHIVE

# ============ 配置 ============
MONTHLY_REVIEW_COUNT = 15         # 月度深度回顾条数
INDEX_FILE = "kb_index.json"      # 研报索引文件
REVIEWED_IDS_FILE = "state/reviewed_titles.json"  # 已回顾标题记录
FEISHU_WEBHOOK = os.environ.get("FEISHU_WEBHOOK", "")


# ============ 研报索引操作 ============

def load_index():
    """加载研报索引"""
    if not os.path.exists(INDEX_FILE):
        print(f"❌ 索引文件 {INDEX_FILE} 不存在")
        return None, 0

    with open(INDEX_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)

    reports = data.get("reports", [])
    print(f"📚 研报索引: {len(reports)} 条 (v{data.get('version','?')})")
    return reports, len(reports)


# ============ 已回顾记录 ============

def load_reviewed_titles():
    """加载已回顾标题"""
    if os.path.exists(REVIEWED_IDS_FILE):
        try:
            with open(REVIEWED_IDS_FILE, "r", encoding="utf-8") as f:
                return set(json.load(f))
        except Exception:
            return set()
    return set()


def save_reviewed_titles(titles):
    """保存已回顾标题"""
    os.makedirs(os.path.dirname(REVIEWED_IDS_FILE), exist_ok=True)
    with open(REVIEWED_IDS_FILE, "w", encoding="utf-8") as f:
        json.dump(list(titles), f, indent=2, ensure_ascii=False)


# ============ 随机抽样 ============

def pick_monthly_review(reports, count=MONTHLY_REVIEW_COUNT):
    """从索引中随机抽取 count 条（优先未回顾过的）"""
    reviewed_titles = load_reviewed_titles()

    unreviewed = [r for r in reports if r["title"] not in reviewed_titles]
    if len(unreviewed) >= count:
        picked = random.sample(unreviewed, count)
    else:
        picked = random.sample(reports, min(count, len(reports)))

    print(f"🎲 月度深度回顾: {len(picked)} 条（未回顾池 {len(unreviewed)} 条）")
    return picked


# ============ 评分 ============

def score_reports(reports):
    """对研报列表评分"""
    results = []
    for i, r in enumerate(reports, 1):
        title = r["title"]
        keywords = extract_keywords(title)
        dims, total = score_one(title, [])
        summary = extract_summary(title, [])
        results.append({
            "title": title,
            "tags": [],
            "keywords": keywords,
            "dims": dims,
            "total": total,
            "summary": summary,
        })
    return results


# ============ 标签分布分析（从标题关键词推断）============

def analyze_topic_distribution(reports, sample_size=50):
    """从标题关键词推断研究方向分布（抽50条做样本）"""
    topics = {
        "深度学习/AI": ["深度学习", "机器学习", "神经网络", "大模型", "LLM", "AI", "Transformer",
                       "BERT", "GRU", "LSTM", "强化学习", "智能体", "Agent"],
        "因子选股": ["因子", "选股", "多因子", "量价因子", "alpha因子"],
        "资产配置/FOF": ["资产配置", "FOF", "风险预算", "配置", "大类资产"],
        "行业/风格轮动": ["行业轮动", "风格轮动", "轮动", "风格"],
        "择时策略": ["择时", "仓位", "买卖点", "时机"],
        "风险管理": ["风险", "回撤", "波动率", "风控", "尾部风险"],
        "债券/可转债/REITs": ["债券", "固收", "可转债", "REITs"],
        "ETF/指数": ["ETF", "指数增强", "指数", "Smart Beta"],
        "AI编程工具": ["编程", "代码", "Copilot", "Claude", "Cursor", "工具"],
        "学海拾珠/文献": ["学海拾珠", "西学东渐", "海外文献"],
    }

    sampled = random.sample(reports, min(sample_size, len(reports)))
    topic_counts = {}
    for r in sampled:
        title_lower = r["title"].lower()
        matched = False
        for topic, keywords in topics.items():
            if any(kw.lower() in title_lower for kw in keywords):
                topic_counts[topic] = topic_counts.get(topic, 0) + 1
                matched = True
        if not matched:
            topic_counts["其他"] = topic_counts.get("其他", 0) + 1

    # 按数量降序排列
    sorted_topics = sorted(topic_counts.items(), key=lambda x: -x[1])
    return sorted_topics


# ============ 报告生成 ============

def generate_monthly_report(month_label, total_count, review_results, reviewed_count, topic_dist):
    """生成月度回顾报告 Markdown（追加到月分析笔记，不覆盖）"""
    lines = []
    lines.append(f"\n\n---\n")
    lines.append(f"# 📈 月度回顾报告 | {month_label}")
    lines.append(f"> 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}\n")

    # === 全库概览 ===
    lines.append("## 📊 全库概览\n")
    lines.append(f"| 统计项 | 数值 |")
    lines.append(f"|-------|------|")
    lines.append(f"| 索引总条目 | {total_count} 条 |")
    lines.append(f"| 本月已回顾 | {reviewed_count} 条（含周回顾） |")
    lines.append(f"| 月度深度回顾 | {len(review_results)} 条 |")

    all_scores = [r["total"] for r in review_results]
    if all_scores:
        lines.append(f"| 回顾均分 | {round(sum(all_scores)/len(all_scores), 2)} |")
        lines.append(f"| 最高分 | {max(all_scores)} |")
        lines.append(f"| 最低分 | {min(all_scores)} |")
    lines.append("")

    # === 研究方向分布 ===
    if topic_dist:
        lines.append("---\n")
        lines.append("## 🔥 研究方向分布（抽样分析）\n")
        lines.append("| 研究方向 | 占比 |")
        lines.append("|---------|------|")
        for topic, count in topic_dist:
            pct = round(count / sum(c for _, c in topic_dist) * 100, 1)
            bar = "█" * int(pct / 5) + "░" * (20 - int(pct / 5))
            lines.append(f"| {topic} | {bar} {pct}% |")
        lines.append("")

    # === 月度深度回顾 ===
    lines.append("---\n")
    lines.append(f"## 🎲 月度深度回顾（{len(review_results)} 条）\n")
    lines.append("> 月度抽样量大于周度回顾，覆盖更广\n")

    sorted_results = sorted(review_results, key=lambda x: -x["total"])
    for i, item in enumerate(sorted_results, 1):
        card = render_score_card(
            i, item["title"], "", item["tags"],
            item["keywords"], item["dims"], item["summary"]
        )
        lines.append(card)

    return "\n".join(lines)


def send_feishu_monthly(month_label, total_count, review_count, review_results):
    """发送飞书月度通知"""
    if not FEISHU_WEBHOOK:
        print("⚠️  FEISHU_WEBHOOK 未配置")
        return

    sorted_results = sorted(review_results, key=lambda x: -x["total"])
    all_scores = [r["total"] for r in review_results]
    avg_score = round(sum(all_scores) / len(all_scores), 2) if all_scores else 0

    elements = [
        {
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": (
                    f"**📊 {month_label}月度回顾**\n"
                    f"索引总条目：{total_count} 条\n"
                    f"本月回顾：{review_count} 条（含周回顾）\n"
                    f"深度回顾：{len(review_results)} 条 | 均分 {avg_score}\n"
                )
            }
        },
        {"tag": "hr"},
        {
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": "**🎲 月度深度回顾 TOP3**"
            }
        },
    ]

    for item in sorted_results[:3]:
        elements.append({
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": f"⭐ **{item['total']}** {item['title']}"
            }
        })

    if len(sorted_results) > 3:
        elements.append({
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": f"... 等 {len(sorted_results)} 条已归档至月分析笔记"
            }
        })

    msg = {
        "msg_type": "interactive",
        "card": {
            "header": {
                "title": {"tag": "plain_text", "content": f"📈 月度研报回顾 - {month_label}"},
                "template": "wathet"
            },
            "elements": elements
        }
    }
    data = json.dumps(msg).encode("utf-8")
    req = urllib_request.Request(FEISHU_WEBHOOK, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib_request.urlopen(req, timeout=10) as resp:
            print(f"✅ 飞书月报已发送")
    except Exception as e:
        print(f"⚠️ 飞书月报失败: {e}")


def find_monthly_note(month_label):
    """在月分析归档笔记本中查找当前月的笔记"""
    monthly_notes = list_notes(folder_id=FOLDER_MONTHLY_ARCHIVE, limit=50)
    for n in monthly_notes:
        title = n.get("title", "")
        if month_label in title:
            return n["note_id"]
    print(f"⚠️ 未找到 {month_label} 的月分析笔记，跳过笔记写入")
    return None


# ============ 主流程 ============

def main():
    print("=" * 60)
    print("📈 月度回顾 v4.0 — 本地索引 + 深度回顾")
    print("=" * 60)

    # 1. 加载索引
    reports, total_count = load_index()
    if not reports:
        print("❌ 无法加载研报索引")
        return False

    # 2. 月度深度回顾抽样
    picked = pick_monthly_review(reports, MONTHLY_REVIEW_COUNT)

    # 3. 评分
    print("📝 开始评分...")
    results = score_reports(picked)

    # 4. 更新已回顾记录
    reviewed = load_reviewed_titles()
    for item in picked:
        reviewed.add(item["title"])
    save_reviewed_titles(reviewed)

    # 5. 研究方向分布分析
    print("📊 分析研究方向分布...")
    topic_dist = analyze_topic_distribution(reports, sample_size=80)

    # 6. 生成报告
    month_label = datetime.now().strftime("%Y年%m月")
    reviewed_count = len(reviewed)

    report = generate_monthly_report(month_label, total_count, results,
                                     reviewed_count, topic_dist)

    # 7. 追加到月分析归档笔记（append_doc 而非 push_note，避免覆盖）
    print("📝 追加到月分析归档笔记...")
    note_id = find_monthly_note(month_label)
    if note_id:
        result = append_doc(note_id, report)
        if result.get("code") == 0:
            print(f"✅ 月度报告已追加到月分析笔记 {note_id}")
        else:
            print(f"❌ 追加失败: {result}")
    else:
        print("⚠️ 未找到月分析笔记，报告仅本地记录")

    # 8. 飞书推送
    send_feishu_monthly(month_label, total_count, reviewed_count, results)

    # 9. 打印摘要
    print(f"\n{'='*60}")
    print(f"📊 月度回顾完成")
    print(f"   索引总条目: {total_count} 条")
    print(f"   本月已回顾: {reviewed_count} 条")
    print(f"   深度回顾: {len(results)} 条")
    if topic_dist:
        print(f"   热门方向: {topic_dist[0][0]} ({topic_dist[0][1]}%)")
    print(f"{'='*60}")
    return True


if __name__ == "__main__":
    success = main()
    sys.exit(0 if success else 1)
