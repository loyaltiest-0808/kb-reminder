#!/usr/bin/env python3
"""
每日盘点（新架构 v3.0 修复版）
修复内容：
1. ✅ 全库扫描（不再仅扫Downloads）
2. ✅ known_items.json 去重机制
3. ✅ 空增量保护（无新增不推送）
4. ✅ 动态日期（无硬编码2025-09-24）
5. ✅ 补全 __main__ 真实执行逻辑
"""
import os
import sys
import json
import subprocess
from datetime import datetime, timedelta
from urllib import request as urllib_request
from scoring import score_one, render_score_card, extract_keywords, extract_summary
from note_api import append_doc, search_note_by_title, list_notes, create_blank_weekly_note
from config.constants import FOLDER_WEEKLY_ARCHIVE, NOTE_DAILY_LOG, BROKER_MAP, TAG_BASE, KB_ID

STATE_FILE = "state/current_week_note_id"
KNOWN_ITEMS_FILE = "state/known_items.json"
FEISHU_WEBHOOK = os.environ.get("FEISHU_WEBHOOK", "")
IMA_OPENAPI_CLIENTID = os.environ.get("IMA_OPENAPI_CLIENTID", "")
IMA_OPENAPI_APIKEY = os.environ.get("IMA_OPENAPI_APIKEY", "")

def _api_call(endpoint, data):
    """通用IMA OpenAPI调用（改进版：捕获stderr）"""
    API_BASE = "https://ima.qq.com/openapi"
    url = f"{API_BASE}/{endpoint}"
    cmd = ["curl", "-s", "-S", "-w", "\n%{http_code}", "--connect-timeout", "10", "--max-time", "20", "-X", "POST", url]
    cmd.extend(["-H", f"ima-openapi-clientid: {IMA_OPENAPI_CLIENTID}"])
    cmd.extend(["-H", f"ima-openapi-apikey: {IMA_OPENAPI_APIKEY}"])
    cmd.extend(["-H", "Content-Type: application/json"])
    cmd.extend(["-d", json.dumps(data, ensure_ascii=False)])
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    try:
        # 提取最后一行HTTP状态码
        lines = result.stdout.strip().rsplit('\n', 1)
        body = lines[0] if len(lines) > 1 else result.stdout
        http_code = lines[-1] if len(lines) > 1 else '?'
        resp = json.loads(body)
        if resp.get("code") != 0:
            print(f"  API返回错误: code={resp.get('code')}, msg={resp.get('message','')}")
            if result.stderr:
                print(f"  curl stderr: {result.stderr[:200]}")
        return resp
    except Exception as e:
        print(f"  curl调用失败: {e}")
        print(f"  HTTP状态码: {http_code if 'http_code' in dir() else '?'}")
        if result.stderr:
            print(f"  curl stderr: {result.stderr[:300]}")
        if result.stdout:
            print(f"  curl stdout: {result.stdout[:200]}")
        return {"code": -1, "error": str(e)}

def list_knowledge_folder(folder_id="", limit=200):
    """获取知识库文件夹内容（正确API路径 openapi/wiki/v1/get_knowledge_list）"""
    data = {"knowledge_base_id": KB_ID, "folder_id": folder_id,
            "cursor": "", "limit": limit}
    print(f"  📡 请求 wiki/v1/get_knowledge_list (folder_id={folder_id!r})")
    result = _api_call("wiki/v1/get_knowledge_list", data)
    if result.get("code") == 0:
        return result.get("data", {}).get("knowledge_list", [])
    print(f"⚠️  get_knowledge_list 失败: {result}")
    return []

def load_known_items():
    if os.path.exists(KNOWN_ITEMS_FILE):
        try:
            with open(KNOWN_ITEMS_FILE, "r") as f:
                return set(json.load(f))
        except:
            return set()
    return set()

def save_known_items(media_ids):
    os.makedirs(os.path.dirname(KNOWN_ITEMS_FILE), exist_ok=True)
    existing = load_known_items()
    all_ids = list(existing | set(media_ids))
    with open(KNOWN_ITEMS_FILE, "w") as f:
        json.dump(all_ids, f, indent=2, ensure_ascii=False)
    print(f"💾 known_items.json 已更新，总计 {len(all_ids)} 条")

def auto_tag_by_title(title):
    title_lower = title.lower()
    matched = []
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
    for tag, keywords in tag_rules:
        if any(kw in title_lower for kw in keywords):
            matched.append(tag)
    return matched[:3] if matched else ["量化综合"]

def scan_whole_knowledge_base():
    print("🔍 开始全库扫描...")
    all_items = []
    folders_to_scan = [""]
    
    for folder_id in folders_to_scan:
        items = list_knowledge_folder(folder_id, limit=500)
        for item in items:
            item["_scanned_folder"] = folder_id
            all_items.append(item)
            if item.get("media_type") == 99:
                folders_to_scan.append(item["media_id"])
    
    print(f"   全库总计: {len(all_items)} 条")
    file_items = [item for item in all_items if item.get("media_type") != 99]
    print(f"   文件数量: {len(file_items)} 条")
    
    known = load_known_items()
    print(f"   已知条目: {len(known)} 条")
    
    new_items = []
    for item in file_items:
        media_id = item["media_id"]
        if media_id not in known:
            filename = item.get("title", "")
            broker, title = parse_filename(filename)
            tags = auto_tag_by_title(title)
            new_items.append({
                "media_id": media_id, "filename": filename,
                "title": title, "broker": broker, "tags": tags
            })
    
    print(f"   ✅ 新增识别: {len(new_items)} 条")
    return new_items

def parse_filename(filename):
    clean_name = filename.replace(".pdf", "").replace(".PDF", "")
    parts = clean_name.split("-", 2)
    if len(parts) >= 3:
        broker = parts[1]
        title = parts[2]
    elif len(parts) == 2:
        broker = parts[0] if len(parts[0]) < 10 else "未知"
        title = parts[1] if len(parts[0]) < 10 else clean_name
    else:
        broker = "未知"
        title = clean_name
    return BROKER_MAP.get(broker, broker), title

def send_feishu_notification(batch_date, count, avg_score, max_score, scores_summary):
    if not FEISHU_WEBHOOK:
        print("⚠️  FEISHU_WEBHOOK 未配置")
        return
    sorted_items = sorted(scores_summary, key=lambda x: -x["total"])
    elements = [{"tag": "div", "text": {"tag": "lark_md", "content": f"📊 **批次 {batch_date}**\\n新增研报 {count} 条 | 平均分 {avg_score} | 最高 {max_score}"}}, {"tag": "hr"}]
    for item in sorted_items[:3]:
        tags_str = " ".join([f"#{t}" for t in item["tags"]])
        kw_str = " ".join(item.get("keywords", [])[:4])
        elements.append({"tag": "div", "text": {"tag": "lark_md", "content": f"**{item['title']}**\\n{item.get('broker', '')}｜{tags_str}\\n🔑 {kw_str}\\n⭐ 总分 {item['total']}/10"}})
    if count > 3:
        elements.append({"tag": "div", "text": {"tag": "lark_md", "content": f"... 等 {count} 条研报已归档"}})
    msg = {"msg_type": "interactive", "card": {"header": {"title": {"tag": "plain_text", "content": f"📊 知识库每日盘点 - {batch_date}"}, "template": "blue"}, "elements": elements}}
    data = json.dumps(msg).encode("utf-8")
    req = urllib_request.Request(FEISHU_WEBHOOK, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib_request.urlopen(req, timeout=10) as resp:
            print(f"✅ 飞书通知已发送")
    except Exception as e:
        print(f"⚠️ 飞书通知失败: {e}")

def get_current_week_note():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE) as f:
            return f.read().strip()
    notes = list_notes(folder_id=FOLDER_WEEKLY_ARCHIVE)
    for n in notes:
        if "周盘点归档（卡片版）" in n["title"] and "已封存" not in n["title"]:
            note_id = n["note_id"]
            os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
            with open(STATE_FILE, "w") as f:
                f.write(note_id)
            return note_id
    today = datetime.now()
    week_start = (today - timedelta(days=today.weekday())).strftime("%Y-%m-%d")
    note_id = create_blank_weekly_note(f"{week_start} ~ 待更新", FOLDER_WEEKLY_ARCHIVE)
    if note_id:
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        with open(STATE_FILE, "w") as f:
            f.write(note_id)
    return note_id

def process_batch(items, batch_date=None):
    if batch_date is None:
        batch_date = datetime.now().strftime("%Y-%m-%d")
    week_note_id = get_current_week_note()
    if not week_note_id:
        print("❌ 无法获取当前周笔记ID")
        return False
    print(f"📅 处理批次: {batch_date}")
    print(f"📦 待处理研报: {len(items)}条")
    
    cards, scores_summary, total_scores = [], [], []
    for i, item in enumerate(items, 1):
        title, broker, tags = item["title"], item["broker"], item["tags"]
        keywords = extract_keywords(title)
        dims, total = score_one(title, tags, keywords)
        summary = extract_summary(title, tags)
        card = render_score_card(i, title, broker, tags, keywords, dims, summary)
        cards.append(card)
        total_scores.append(total)
        scores_summary.append({"num": i, "title": title, "broker": broker, "tags": tags, "total": total})
    
    batch_header = f"\n## {batch_date} 批次（{len(items)}条）\n\n---\n\n"
    full_content = batch_header + "\n".join(cards)
    result = append_doc(week_note_id, full_content)
    if result.get("code") != 0:
        print(f"❌ 追加到周笔记失败")
        return False
    print(f"✅ 已追加 {len(items)} 张卡片到周笔记")
    
    avg_score = round(sum(total_scores) / len(total_scores), 2)
    max_score = max(total_scores)
    top3 = sorted(scores_summary, key=lambda x: -x["total"])[:3]
    top3_titles = "、".join([x["title"][:15] + "..." for x in top3])
    daily_row = f"\n| {batch_date} | {len(items)} | {avg_score} | {max_score} | {top3_titles} |"
    append_doc(NOTE_DAILY_LOG, daily_row)
    print("✅ 每日盘点日志已更新")
    
    output = {"batch_date": batch_date, "count": len(items), "avg": avg_score, "items": scores_summary}
    os.makedirs("outputs", exist_ok=True)
    with open(f"outputs/evaluation_{batch_date}.json", "w") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)
    
    print(f"\n🎉 批次处理完成！平均分: {avg_score}，最高分: {max_score}")
    send_feishu_notification(batch_date, len(items), avg_score, max_score, scores_summary)
    return True

if __name__ == "__main__":
    print("📊 每日盘点开始...")
    new_items = scan_whole_knowledge_base()
    
    # ✅ 空增量保护：无新增直接退出，不推送
    if not new_items:
        print("📭 今日无新增研报，无需处理")
        print("✅ 执行完成")
        sys.exit(0)
    
    # ✅ 动态日期（不再硬编码2025-09-24！）
    batch_date = datetime.now().strftime("%Y-%m-%d")
    print(f"📅 当前批次日期: {batch_date}")
    
    # 处理批次
    success = process_batch(new_items, batch_date)
    
    # ✅ 更新去重文件
    if success:
        media_ids = [item["media_id"] for item in new_items]
        save_known_items(media_ids)
        print("✅ 全部完成！")
    else:
        print("❌ 处理失败")
        sys.exit(1)

