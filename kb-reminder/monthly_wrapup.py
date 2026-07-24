#!/usr/bin/env python3
"""
月汇总脚本（每月最后一天执行 v3.0）
1. 读取本月所有周卡片笔记内容
2. 生成本月分析总结
3. 汇总到月度笔记
4. 飞书通知：TOP5卡片 + 其余精简 + 热门研究方向
"""
import os
import json
import glob
from datetime import datetime, timedelta
from statistics import mean, median
from urllib import request as urllib_request
from note_api import append_doc, list_notes, push_note
from config.constants import FOLDER_MONTHLY_ARCHIVE

FEISHU_WEBHOOK = os.environ.get("FEISHU_WEBHOOK", "")


def send_feishu_monthly(month, count, avg, count_8_plus, hot_topics, top5):
    """发送飞书月报通知"""
    if not FEISHU_WEBHOOK:
        return

    elements = [
        {
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": f"**📊 {month}月概览**\n研报总数: {count} 条　平均分: {avg}\n8分+优质研报: {count_8_plus} 条"
            }
        },
        {"tag": "hr"},
        {
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": f"**🔥 热门研究方向**\n{'、'.join(hot_topics[:5])}"
            }
        },
        {"tag": "hr"}
    ]

    # TOP5 展示
    for item in top5:
        elements.append({
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": f"⭐ **{item['total']}** {item['title']}\n{' / '.join(item['tags'])}"
            }
        })

    msg = {
        "msg_type": "interactive",
        "card": {
            "header": {
                "title": {"tag": "plain_text", "content": f"📈 月度研报分析 - {month}月"},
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
            print(f"✅ 飞书月报已发送 (status={resp.status})")
    except Exception as e:
        print(f"⚠️ 飞书月报失败: {e}")


def collect_monthly_scores(month=None):
    """收集本月所有批次的评分"""
    if month is None:
        month = datetime.now().strftime("%Y-%m")

    all_items = []
    outputs_dir = "outputs"
    if not os.path.exists(outputs_dir):
        return all_items

    for f in glob.glob(f"{outputs_dir}/evaluation_*.json"):
        if month in f:
            with open(f) as fp:
                data = json.load(fp)
                all_items.extend(data["items"])
    return all_items


def generate_monthly_analysis(items, month):
    """生成本月分析报告"""
    if not items:
        return "## 📈 本月分析\n\n无新增研报数据"

    scores = [x["total"] for x in items]
    avg_score = round(mean(scores), 2)
    med_score = round(median(scores), 1)
    max_score = max(scores)
    count_8_plus = sum(1 for s in scores if s >= 8.0)

    # 统计热门标签
    tag_count = {}
    for item in items:
        for tag in item["tags"]:
            tag_count[tag] = tag_count.get(tag, 0) + 1
    hot_topics = sorted(tag_count.items(), key=lambda x: -x[1])[:5]

    # TOP5
    top5 = sorted(items, key=lambda x: -x["total"])[:5]

    report = f"""
# 📈 月度研报分析 | {month}月

## 概览统计

| 统计项 | 数值 |
|:-------|-----:|
| 研报总数 | {len(items)}条 |
| 平均分 | {avg_score} |
| 中位数 | {med_score} |
| 最高分 | {max_score} |
| 8分+数量 | {count_8_plus}条 |

## 🔥 热门研究方向

{', '.join([f'{t[0]}({t[1]}篇)' for t in hot_topics])}

## ⭐ 本月TOP5研报

"""

    for i, item in enumerate(top5, 1):
        report += f"""
### {i}. {item['title']}
- 评分: {item['total']}
- 标签: {' / '.join(item['tags'])}
- 摘要: {item.get('summary', '无')}

"""

    report += "\n---\n\n*本报告由知识库三级归档系统自动生成*"
    return report


def get_or_create_monthly_note(month):
    """获取或创建月度笔记"""
    notes = list_notes(folder_id=FOLDER_MONTHLY_ARCHIVE)
    for n in notes:
        if f"月度研报分析 | {month}月" in n["title"]:
            return n["note_id"]

    # 创建新的
    content = f"# 📈 月度研报分析 | {month}月\n\n> 本月研报汇总与深度分析"
    result = push_note(content=content)
    if result.get("code") == 0:
        return result.get("data", {}).get("note_id")
    return None


def main():
    print("📊 开始月度汇总...")

    month = datetime.now().strftime("%Y-%m")
    print(f"📅 处理月份: {month}")

    # 1. 收集本月所有评分
    items = collect_monthly_scores(month)
    if not items:
        print("⚠️ 本月无评分数据")
        return False

    print(f"📦 汇总 {len(items)} 条研报")

    # 2. 生成月度分析
    analysis = generate_monthly_analysis(items, month)

    # 3. 获取或创建月度笔记并推送
    note_id = get_or_create_monthly_note(month)
    if not note_id:
        print("❌ 无法获取月度笔记")
        return False

    # 推送分析内容
    result = push_note(note_id=note_id, content=analysis)
    if result.get("code") != 0:
        print(f"❌ 推送月度分析失败: {result}")
        return False
    print(f"✅ 月度分析已推送: {note_id}")

    # 4. 飞书通知
    scores = [x["total"] for x in items]
    avg_score = round(mean(scores), 2)
    count_8_plus = sum(1 for s in scores if s >= 8.0)

    tag_count = {}
    for item in items:
        for tag in item["tags"]:
            tag_count[tag] = tag_count.get(tag, 0) + 1
    hot_topics = sorted(tag_count.keys(), key=lambda t: -tag_count[t])
    top5 = sorted(items, key=lambda x: -x["total"])[:5]

    send_feishu_monthly(month, len(items), avg_score, count_8_plus, hot_topics, top5)

    print("\n🎉 月度汇总完成！")
    return True


if __name__ == "__main__":
    main()
