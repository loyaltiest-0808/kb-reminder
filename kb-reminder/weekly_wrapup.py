#!/usr/bin/env python3
"""
周度回顾脚本（v4.0 — 本地索引随机回顾）
============================================
改造说明（2026-07-27）：
  - 不再依赖知识库 OpenAPI（该接口已不可用）
  - 改为从本地 kb_index.json（随仓库维护）中随机抽样
  - 核心功能：每周随机回顾 10 条存量研报 + 全库统计概览
  - 输出到「月分析归档」笔记本 + 飞书推送

架构定位：
  每日盘点（daily_inventory.py）→ 增量处理，有新入库才出卡片
  周度回顾（weekly_wrapup.py） → 从本地索引随机抽样，每周必出报告
  两条线互相独立，互不依赖

数据维护：
  kb_index.json 由 AI 在每次知识库有较大变动时手动同步更新，
  包含全库所有研报的标题。评分完全本地化（无需API调用）。
"""
import os
import json
import random
import sys
from datetime import datetime, timedelta
from urllib import request as urllib_request

from scoring import score_one, render_score_card, extract_keywords, extract_summary
from note_api import append_doc, list_notes
from config.constants import FOLDER_MONTHLY_ARCHIVE

# ============ 配置 ============
RANDOM_REVIEW_COUNT = 10          # 每周随机回顾条数
INDEX_FILE = "kb_index.json"      # 研报索引文件
REVIEWED_IDS_FILE = "state/reviewed_titles.json"  # 已回顾标题记录
FEISHU_WEBHOOK = os.environ.get("FEISHU_WEBHOOK", "")


# ============ 研报索引操作 ============

def load_index():
    """加载研报索引"""
    if not os.path.exists(INDEX_FILE):
        print(f"❌ 索引文件 {INDEX_FILE} 不存在")
        return None

    with open(INDEX_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)

    reports = data.get("reports", [])
    print(f"📚 研报索引已加载: {len(reports)} 条 (version={data.get('version','?')})")
    return reports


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
    print(f"💾 已记录 {len(titles)} 条已回顾标题")


# ============ 随机回顾抽样 ============

def pick_random_review(reports, count=RANDOM_REVIEW_COUNT):
    """从索引中随机抽取 count 条（尽量避开已回顾过的）"""
    reviewed_titles = load_reviewed_titles()

    # 优先从未回顾的条目中抽
    unreviewed = [r for r in reports if r["title"] not in reviewed_titles]

    if len(unreviewed) >= count:
        picked = random.sample(unreviewed, count)
    else:
        # 不够则允许重复，从全库补抽
        picked = random.sample(reports, min(count, len(reports)))

    print(f"🎲 随机抽取 {len(picked)} 条回顾（未回顾池 {len(unreviewed)} 条）")
    return picked


# ============ 评分 ============

def score_reports(reports):
    """对研报列表做评分，返回结构化结果"""
    results = []
    for i, r in enumerate(reports, 1):
        title = r["title"]
        tags = []  # 留空让 auto_tag 自动推断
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


# ============ 报告生成 ============

def generate_weekly_report(week_range_str, review_results, total_count):
    """生成周度回顾报告 Markdown"""
    lines = []
    lines.append(f"# 📈 周度回顾报告 | {week_range_str}")
    lines.append(f"> 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}")
    lines.append(f"**研报索引总数**：{total_count} 条\n")

    # === 全库概览 ===
    lines.append("## 📊 本周概览\n")
    lines.append(f"| 统计项 | 数值 |")
    lines.append(f"|-------|------|")
    lines.append(f"| 索引总条目 | {total_count} 条 |")
    lines.append(f"| 随机回顾 | {len(review_results)} 条 |")

    # 统计分数分布
    all_scores = [r["total"] for r in review_results]
    if all_scores:
        lines.append(f"| 回顾均分 | {round(sum(all_scores)/len(all_scores), 2)} |")
        lines.append(f"| 最高分 | {max(all_scores)} |")
        lines.append(f"| 最低分 | {min(all_scores)} |")
    lines.append("")

    # === 随机回顾 ===
    lines.append("---\n")
    lines.append(f"## 🎲 随机回顾（{len(review_results)} 条）\n")
    lines.append("> 从全库随机抽样，每周不同，唤醒存量知识记忆\n")

    sorted_results = sorted(review_results, key=lambda x: -x["total"])
    for i, item in enumerate(sorted_results, 1):
        card = render_score_card(
            i, item["title"], "", item["tags"],
            item["keywords"], item["dims"], item["summary"]
        )
        lines.append(card)

    return "\n".join(lines)


def send_feishu_weekly(week_range, count, total_count, review_results):
    """发送飞书周度回顾通知"""
    if not FEISHU_WEBHOOK:
        print("⚠️  FEISHU_WEBHOOK 未配置")
        return

    sorted_results = sorted(review_results, key=lambda x: -x["total"])

    elements = [
        {
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": (
                    f"**📊 知识库周度回顾**\n"
                    f"时间范围：{week_range}\n"
                    f"索引总条目：{total_count} 条\n"
                    f"随机回顾：{count} 条\n"
                )
            }
        },
        {"tag": "hr"},
        {
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": "**🎲 本周随机回顾 TOP3**"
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
                "title": {"tag": "plain_text", "content": f"📈 知识库周度回顾 - {week_range}"},
                "template": "purple"
            },
            "elements": elements
        }
    }
    data = json.dumps(msg).encode("utf-8")
    req = urllib_request.Request(FEISHU_WEBHOOK, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib_request.urlopen(req, timeout=10) as resp:
            print(f"✅ 飞书周报已发送")
    except Exception as e:
        print(f"⚠️ 飞书周报失败: {e}")


# ============ 主流程 ============

def main():
    print("=" * 60)
    print("📈 知识库周度回顾 v4.0 — 本地索引随机回顾")
    print("=" * 60)

    # 1. 加载研报索引
    reports = load_index()
    if not reports:
        print("❌ 无法加载研报索引，退出")
        return False

    # 2. 随机回顾抽样
    picked = pick_random_review(reports, RANDOM_REVIEW_COUNT)

    # 3. 评分
    print("📝 开始评分...")
    results = score_reports(picked)

    # 4. 更新已回顾记录
    reviewed = load_reviewed_titles()
    for item in picked:
        reviewed.add(item["title"])
    save_reviewed_titles(reviewed)

    # 5. 生成报告
    today = datetime.now()
    monday = (today - timedelta(days=today.weekday())).strftime("%Y-%m-%d")
    sunday = (today - timedelta(days=today.weekday()) + timedelta(days=6)).strftime("%Y-%m-%d")
    week_range = f"{monday} ~ {sunday}"

    report = generate_weekly_report(week_range, results, len(reports))

    # 6. 写入月分析归档笔记
    print("📝 写入月分析归档笔记...")
    month_label1 = datetime.now().strftime('%Y年%m月')    # 2026年07月
    month_label2 = datetime.now().strftime('%Y年%-m月')   # 2026年7月 (无前导零)
    monthly_notes = list_notes(folder_id=FOLDER_MONTHLY_ARCHIVE, limit=50)

    target_note_id = None
    for n in monthly_notes:
        title = n.get("title", "")
        if month_label1 in title or month_label2 in title:
            target_note_id = n["note_id"]
            break

    if target_note_id:
        result = append_doc(target_note_id, "\n\n" + report)
        if result.get("code") == 0:
            print(f"✅ 周回顾已追加到月分析笔记 {target_note_id}")
        else:
            print(f"❌ 追加失败: {result}")
    else:
        print(f"⚠️ 未找到 {month_label1}/{month_label2} 的月分析笔记，报告仅本地记录")

    # 7. 飞书推送
    send_feishu_weekly(week_range, len(results), len(reports), results)

    # 8. 打印摘要
    print(f"\n{'='*60}")
    print(f"📊 周度回顾完成")
    print(f"   索引总条目: {len(reports)} 条")
    print(f"   随机回顾: {len(results)} 条")
    print(f"{'='*60}")
    return True


if __name__ == "__main__":
    success = main()
    sys.exit(0 if success else 1)
