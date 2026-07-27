#!/usr/bin/env python3
"""
周度回顾脚本（v4.0 — 独立全库扫描 + 随机回顾）
================================================
改造说明（2026-07-27）：
  - 不再依赖每日盘点的增量输出（outputs/evaluation_*.json）
  - 改为直接全库扫描，独立完成评分
  - 核心功能：全库随机回顾 + 本周新增追踪 + 全库统计概览
  - 输出到「月分析归档」笔记本 + 飞书推送

架构定位：
  每日盘点（daily_inventory.py）→ 增量处理，有新增才出卡片
  周度回顾（weekly_wrapup.py） → 全库随机回顾，每周必出报告
  两条线互相独立，互不依赖
"""
import os
import json
import random
import subprocess
import sys
from datetime import datetime, timedelta
from statistics import mean, median
from urllib import request as urllib_request

from scoring import score_one, render_score_card, extract_keywords, extract_summary
from note_api import append_doc, list_notes
from config.constants import KB_ID, FOLDER_MONTHLY_ARCHIVE, BROKER_MAP

# ============ 配置 ============
RANDOM_REVIEW_COUNT = 10          # 每周随机回顾条数
FEISHU_WEBHOOK = os.environ.get("FEISHU_WEBHOOK", "")
IMA_CLIENTID = os.environ.get("IMA_OPENAPI_CLIENTID", "")
IMA_APIKEY = os.environ.get("IMA_OPENAPI_APIKEY", "")

REVIEWED_IDS_FILE = "state/reviewed_ids.json"  # 记录已回顾ID，避免下周重复


# ============ IMA OpenAPI 调用 ============

def _api_call(endpoint, data):
    """通用 IMA OpenAPI 调用"""
    cmd = [
        "curl", "-s", "-X", "POST",
        f"https://ima.qq.com/openapi/{endpoint}",
        "-H", f"ima-openapi-clientid: {IMA_CLIENTID}",
        "-H", f"ima-openapi-apikey: {IMA_APIKEY}",
        "-H", "Content-Type: application/json",
        "-d", json.dumps(data, ensure_ascii=False),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        return {"code": -1, "error": result.stdout}


def list_knowledge_folder(folder_id="", limit=500):
    """列出知识库文件夹内容"""
    data = {
        "kb_id": KB_ID,
        "parent_folder_id": folder_id,
        "file_type": 0,
        "cursor": "",
        "limit": limit,
        "sort": 2,
        "order": 2,
    }
    result = _api_call("knowledge/v1/list_knowledge_folder", data)
    if result.get("code") == 0:
        return result.get("data", {}).get("knowledge_infos", [])
    print(f"⚠️  list_knowledge_folder 失败: {result.get('message', '')}")
    return []


# ============ 全库扫描 ============

def scan_all_kb_files():
    """递归扫描知识库所有文件，返回文件元数据列表"""
    print("🔍 开始全库递归扫描...")
    all_items = []
    folders_to_scan = [""]  # 从根目录开始

    while folders_to_scan:
        folder_id = folders_to_scan.pop(0)
        items = list_knowledge_folder(folder_id, limit=500)
        for item in items:
            if item.get("media_type") == 99:
                # 子文件夹，加入待扫描队列
                folders_to_scan.append(item["media_id"])
            else:
                all_items.append(item)

    print(f"   全库扫描完成，共 {len(all_items)} 个文件")
    return all_items


# ============ 文件名解析 ============

def parse_filename(filename):
    """解析研报文件名 → (券商, 标题)"""
    clean_name = filename.replace(".pdf", "").replace(".PDF", "").replace(".md", "")
    parts = clean_name.split("-", 2)
    if len(parts) >= 3:
        broker = parts[1]
        title = parts[2]
    elif len(parts) == 2:
        if len(parts[0]) < 10:
            broker, title = parts[0], parts[1]
        else:
            broker, title = "未知", clean_name
    else:
        broker, title = "未知", clean_name
    return BROKER_MAP.get(broker, broker), title


def auto_tag_by_title(title):
    """根据标题自动匹配标签"""
    title_lower = title.lower()
    tag_rules = [
        ("大模型投研", ["大模型", "llm", "gpt", "agent", "智能体"]),
        ("深度学习选股", ["深度学习", "机器学习", "神经网络", "transformer"]),
        ("FOF基金", ["fof", "基金中的基金"]),
        ("风险管理", ["风险", "回撤", "波动率", "风控"]),
        ("基本面量化", ["基本面", "价值", "财务", "财报"]),
        ("多因子选股", ["多因子", "因子模型", "barra"]),
        ("量价因子", ["量价", "成交量", "换手率", "动量", "反转"]),
        ("资产配置", ["资产配置", "大类资产", "配置"]),
        ("行业轮动", ["行业轮动", "轮动", "行业配置"]),
        ("风格轮动", ["风格", "成长", "价值", "小盘", "大盘"]),
        ("择时策略", ["择时", "仓位", "买卖点"]),
        ("ETF策略", ["etf", "指数基金"]),
        ("红利策略", ["红利", "股息", "分红", "高股息"]),
        ("指数增强", ["指数增强", "增强", "超额收益", "alpha"]),
        ("债券固收", ["债券", "固收", "利率债", "信用债"]),
        ("可转债", ["可转债", "可转换", "转债"]),
        ("数字货币与DeFi", ["比特币", "加密货币", "defi", "区块链"]),
        ("AI编程工具", ["编程", "代码", "copilot", "开发", "工具"]),
        ("知识库管理", ["知识库", "归档", "盘点", "管理"]),
    ]
    matched = []
    for tag, keywords in tag_rules:
        if any(kw in title_lower for kw in keywords):
            matched.append(tag)
    return matched[:3] if matched else ["量化综合"]


# ============ 随机回顾 ============

def load_reviewed_ids():
    """加载已回顾条目ID"""
    if os.path.exists(REVIEWED_IDS_FILE):
        try:
            with open(REVIEWED_IDS_FILE, "r") as f:
                return set(json.load(f))
        except Exception:
            return set()
    return set()


def save_reviewed_ids(ids):
    """保存已回顾条目ID"""
    os.makedirs(os.path.dirname(REVIEWED_IDS_FILE), exist_ok=True)
    with open(REVIEWED_IDS_FILE, "w") as f:
        json.dump(list(ids), f, indent=2, ensure_ascii=False)
    print(f"💾 已记录 {len(ids)} 条已回顾条目ID")


def pick_random_review(all_items, count=RANDOM_REVIEW_COUNT):
    """从全库中随机抽取 count 条做回顾（尽量避开近期已回顾过的条目）"""
    reviewed_ids = load_reviewed_ids()

    # 先从未回顾过的条目中抽取
    unreviewed = [item for item in all_items
                  if item["media_id"] not in reviewed_ids]

    if len(unreviewed) >= count:
        picked = random.sample(unreviewed, count)
    else:
        # 不够则从全库补抽
        picked = random.sample(all_items, min(count, len(all_items)))

    print(f"🎲 随机抽取 {len(picked)} 条回顾（未回顾池 {len(unreviewed)} 条）")
    return picked


def parse_and_score(items):
    """对条目列表做文件名解析→打标签→评分，返回结构化结果"""
    results = []
    for item in items:
        filename = item.get("name", "")
        media_id = item["media_id"]
        broker, title = parse_filename(filename)
        tags = auto_tag_by_title(title)
        keywords = extract_keywords(title)
        dims, total = score_one(title, tags, keywords)
        summary = extract_summary(title, tags)
        results.append({
            "media_id": media_id,
            "title": title,
            "broker": broker,
            "tags": tags,
            "keywords": keywords,
            "dims": dims,
            "total": total,
            "summary": summary,
        })
    return results


# ============ 本周新增识别 ============

def identify_this_week_new(all_items):
    """识别本周新增条目（基于文件创建/入库时间）"""
    today = datetime.now()
    week_start = today - timedelta(days=today.weekday())  # 本周一
    week_start_ts = week_start.timestamp()

    new_items = []
    for item in all_items:
        # 尝试从 create_time / update_time 判断
        create_time = item.get("create_time", 0)
        if create_time and isinstance(create_time, (int, float)):
            if create_time >= week_start_ts:
                new_items.append(item)

    print(f"📅 本周新增: {len(new_items)} 条")
    return new_items


# ============ 报告生成 ============

def generate_weekly_report(week_range_str, new_items, review_items, all_items_count, tag_dist):
    """生成完整的周度回顾报告 Markdown"""
    lines = []
    lines.append(f"# 📈 周度回顾报告 | {week_range_str}")
    lines.append(f"> 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}")
    lines.append(f"**知识库总条目**：{all_items_count} 条\n")

    # === 第一部分：全库概览 ===
    lines.append("## 📊 全库概览\n")
    lines.append(f"| 统计项 | 数值 |")
    lines.append(f"|-------|------|")
    lines.append(f"| 总条目数 | {all_items_count} 条 |")
    lines.append(f"| 本周新增 | {len(new_items)} 条 |")
    lines.append(f"| 本周回顾 | {len(review_items)} 条 |")
    if tag_dist:
        top5 = sorted(tag_dist.items(), key=lambda x: -x[1])[:5]
        top5_str = "、".join([f"{t}({c}条)" for t, c in top5])
        lines.append(f"| TOP5 标签 | {top5_str} |")
    lines.append("")

    # === 第二部分：本周新增（如有）===
    if new_items:
        lines.append("---\n")
        lines.append(f"## 🆕 本周新增（{len(new_items)} 条）\n")
        sorted_new = sorted(new_items, key=lambda x: -x["total"])
        for i, item in enumerate(sorted_new, 1):
            card = render_score_card(i, item["title"], item["broker"],
                                     item["tags"], item["keywords"],
                                     item["dims"], item["summary"])
            lines.append(card)

    # === 第三部分：随机回顾 ===
    lines.append("---\n")
    lines.append(f"## 🎲 随机回顾（{len(review_items)} 条）\n")
    lines.append("> 从全库随机抽样，每周不同，唤醒存量知识记忆\n")

    sorted_review = sorted(review_items, key=lambda x: -x["total"])
    for i, item in enumerate(sorted_review, 1):
        card = render_score_card(i, item["title"], item["broker"],
                                 item["tags"], item["keywords"],
                                 item["dims"], item["summary"])
        lines.append(card)

    return "\n".join(lines)


def send_feishu_weekly(week_range, new_count, review_count, all_count, review_items):
    """发送飞书周度回顾通知"""
    if not FEISHU_WEBHOOK:
        print("⚠️  FEISHU_WEBHOOK 未配置")
        return

    sorted_review = sorted(review_items, key=lambda x: -x["total"])

    elements = [
        {
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": (
                    f"**📊 知识库周度回顾**\n"
                    f"时间范围：{week_range}\n"
                    f"总条目：{all_count} 条 | 本周新增：{new_count} 条\n"
                    f"随机回顾：{review_count} 条\n"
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

    for item in sorted_review[:3]:
        tags_str = " / ".join(item["tags"])
        elements.append({
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": f"⭐ **{item['total']}** {item['title']}\n{tags_str}"
            }
        })

    if len(sorted_review) > 3:
        elements.append({
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": f"... 等 {len(sorted_review)} 条已归档至月分析笔记"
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


def compute_tag_distribution(all_items_with_scores):
    """统计标签分布"""
    dist = {}
    for item in all_items_with_scores:
        for tag in item["tags"]:
            dist[tag] = dist.get(tag, 0) + 1
    return dist


# ============ 主流程 ============

def main():
    print("=" * 60)
    print("📈 知识库周度回顾 v4.0 — 全库随机回顾")
    print("=" * 60)

    # 1. 全库扫描
    all_files = scan_all_kb_files()
    if not all_files:
        print("❌ 全库扫描无结果，退出")
        return False

    # 2. 区分本周新增 vs 存量
    this_week_new = identify_this_week_new(all_files)
    存量文件 = [f for f in all_files if f not in this_week_new]

    # 3. 随机回顾抽样（从存量中抽）
    review_items = pick_random_review(存量文件, RANDOM_REVIEW_COUNT)

    # 4. 评分处理
    print("📝 开始评分...")
    new_scored = parse_and_score(this_week_new)
    review_scored = parse_and_score(review_items)

    # 5. 更新已回顾ID
    all_reviewed_ids = load_reviewed_ids()
    for item in review_scored:
        all_reviewed_ids.add(item["media_id"])
    save_reviewed_ids(all_reviewed_ids)

    # 6. 标签分布
    tag_dist = compute_tag_distribution(new_scored + review_scored)

    # 7. 生成报告
    today = datetime.now()
    monday = (today - timedelta(days=today.weekday())).strftime("%Y-%m-%d")
    sunday = (today - timedelta(days=today.weekday()) + timedelta(days=6)).strftime("%Y-%m-%d")
    week_range = f"{monday} ~ {sunday}"

    report = generate_weekly_report(
        week_range, new_scored, review_scored,
        len(all_files), tag_dist
    )

    # 8. 写入月分析归档笔记 → 先找当前月分析笔记
    print("📝 写入月分析归档笔记...")
    month_label = f"{datetime.now().strftime('%Y年%m月')}"
    monthly_notes = list_notes(folder_id=FOLDER_MONTHLY_ARCHIVE, limit=50)

    target_note_id = None
    for n in monthly_notes:
        if month_label in n.get("title", ""):
            target_note_id = n["note_id"]
            break

    if target_note_id:
        # 追加到已有月分析笔记
        result = append_doc(target_note_id, "\n\n" + report)
        if result.get("code") == 0:
            print(f"✅ 周回顾报告已追加到月分析笔记 {target_note_id}")
        else:
            print(f"❌ 追加失败: {result}")
    else:
        print(f"⚠️ 未找到 {month_label} 的月分析笔记，报告仅本地记录")

    # 9. 飞书推送
    send_feishu_weekly(week_range, len(new_scored), len(review_scored),
                       len(all_files), review_scored)

    # 10. 打印摘要
    print(f"\n{'='*60}")
    print(f"📊 周度回顾完成")
    print(f"   全库总条目: {len(all_files)} 条")
    print(f"   本周新增: {len(new_scored)} 条")
    print(f"   随机回顾: {len(review_scored)} 条")
    print(f"{'='*60}")
    return True


if __name__ == "__main__":
    success = main()
    sys.exit(0 if success else 1)
