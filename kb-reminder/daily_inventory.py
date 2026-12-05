#!/usr/bin/env python3
"""
每日盘点（新架构 v3.0.2）
更新内容：
1. 有新增 → 正常入库 + 飞书推送（同现有流程）
2. 无新增 → 从 kb_index.json 随机抽取一条做回顾展示并推送
"""
import os
import sys
import json
import time
import random
import subprocess
from datetime import datetime, timedelta
from urllib import request as urllib_request
from scoring import score_one, render_score_card, extract_keywords, extract_summary
from note_api import append_doc, search_note_by_title, list_notes, create_blank_weekly_note
from config.constants import FOLDER_WEEKLY_ARCHIVE, NOTE_DAILY_LOG, BROKER_MAP, TAG_BASE, KB_ID

STATE_FILE = "state/current_week_note_id"
KNOWN_ITEMS_FILE = "state/known_items.json"
REVIEWED_FILE = "state/reviewed_media_ids.json"
KB_INDEX_FILE = "kb_index.json"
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

def list_knowledge_folder(folder_id="", limit=50, cursor=""):
    """获取知识库文件夹内容（正确API路径 openapi/wiki/v1/get_knowledge_list）
    API limit 上限为 50，必须配合 cursor 分页
    返回 (items, ok, error_msg, next_cursor, is_end)：ok=False 表示API调用失败（认证/网络等）"""
    data = {"knowledge_base_id": KB_ID, "folder_id": folder_id,
            "cursor": cursor, "limit": limit}
    print(f"  📡 请求 wiki/v1/get_knowledge_list (folder_id={folder_id!r}, cursor={cursor[:12]!r})")
    result = _api_call("wiki/v1/get_knowledge_list", data)
    if result.get("code") == 0:
        resp_data = result.get("data", {})
        return (resp_data.get("knowledge_list", []), True, "",
                resp_data.get("next_cursor", ""), resp_data.get("is_end", True))
    err_msg = f"code={result.get('code')}, msg={result.get('message') or result.get('msg') or ''}"
    print(f"⚠️  get_knowledge_list 失败: {result}")
    return [], False, err_msg, "", True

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


def auto_tag(title, broker=""):
    """自动打标签（与手动入库规则对齐）：
    优先 DeepSeek LLM 语义分类（1-3个标签，从20个标签体系中选择）→ 失败降级关键词匹配"""
    deepseek_key = os.environ.get("DEEPSEEK_API_KEY", "")
    if not deepseek_key:
        print("  ⚙️  DEEPSEEK_API_KEY 未配置，降级关键词匹配")
        return auto_tag_by_title(title)
    try:
        result = _classify_tags_with_llm(title, broker, deepseek_key)
        if result:
            print(f"  🤖 LLM语义分类: {title[:24]}... → {result}")
            return result
    except Exception as e:
        print(f"  ⚠️  LLM分类失败: {e}，降级关键词匹配")
    return auto_tag_by_title(title)


def _classify_tags_with_llm(title, broker, api_key):
    """调用 DeepSeek 从20个标签中选出1-3个语义匹配的标签"""
    tag_list_str = "、".join(sorted(TAG_BASE.keys()))
    prompt = (
        "你是一名金融投研领域的知识库管理员。请根据以下研报标题，从给定的标签体系中选出最匹配的1-3个标签。\n\n"
        f"可用标签（只能从以下选择，不得自创）：{tag_list_str}\n\n"
        f"标题：{title}\n"
        f"出处：{broker}\n\n"
        "要求：\n"
        "1. 只输出标签名，多个标签用顿号（、）分隔，不要输出任何解释或符号\n"
        "2. 选1-3个，按匹配度从高到低排列\n"
        "3. 标题属于金融工程/量化研究主题但无法精确匹配时，输出：量化综合\n"
        "4. 标题明显属于AI工具/编程/Agent等非金融主题时，选择：AI编程工具\n\n"
        "输出示例：量价因子、择时策略"
    )
    payload = json.dumps({
        "model": "deepseek-chat",
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 60,
        "temperature": 0.1,
    }).encode("utf-8")
    req = urllib_request.Request(
        "https://api.deepseek.com/v1/chat/completions",
        data=payload, method="POST"
    )
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", f"Bearer {api_key}")
    with urllib_request.urlopen(req, timeout=30) as resp:
        result = json.loads(resp.read().decode("utf-8"))
    content = result.get("choices", [{}])[0].get("message", {}).get("content", "").strip()
    if not content:
        return None
    # 解析：按顿号/逗号/空格分割，过滤只保留合法标签
    parts = [p.strip() for p in content.replace("，", "、").split("、") if p.strip()]
    valid = [p for p in parts if p in TAG_BASE][:3]
    return valid if valid else None

def get_broker_from_title(title):
    """从文件标题提取出处/券商"""
    for pattern, full_name in BROKER_MAP.items():
        if pattern in title:
            return full_name
    # 尝试按文件名格式解析：日期-券商-标题
    parts = title.split("-", 2)
    if len(parts) >= 3:
        return parts[1]
    return "知识库"

def scan_untagged_items():
    """全库递归扫描（cursor 分页），找出所有未打标签的文件条目
    判定规则与手动入库一致：tags 为空 = 待处理（不再依赖 known_items.json）
    返回 (items, scan_ok, scan_error)：scan_ok=False 表示API调用失败（非"真无新增"）"""
    print("🔍 开始全库扫描...")
    all_items = []
    folders_to_scan = [""]
    seen_folders = set()
    scan_ok = True
    scan_errors = []

    for folder_id in folders_to_scan:
        if folder_id in seen_folders:
            continue
        seen_folders.add(folder_id)
        cursor = ""
        while True:
            items, ok, err, next_cursor, is_end = list_knowledge_folder(folder_id, limit=50, cursor=cursor)
            if not ok:
                scan_ok = False
                scan_errors.append(err)
                break
            for item in items:
                item["_scanned_folder"] = folder_id
                all_items.append(item)
                if item.get("media_type") == 99:
                    folders_to_scan.append(item["media_id"])
            if is_end or not next_cursor:
                break
            cursor = next_cursor

    print(f"   全库总计: {len(all_items)} 条")
    file_items = [item for item in all_items if item.get("media_type") != 99]
    print(f"   文件数量: {len(file_items)} 条")

    # 仅扫描成功且拿到数据时才同步索引（避免失败时把索引覆盖成 0 条）
    if scan_ok and file_items:
        sync_kb_index(file_items)
    elif not scan_ok:
        print("⚠️  扫描失败，跳过索引同步（保留既有索引）")

    untagged = [item for item in file_items if not item.get("tags")]
    print(f"   未打标签: {len(untagged)} 条")

    pending_items = []
    for item in untagged:
        filename = item.get("title", "")
        broker, title = parse_filename(filename)
        tags = auto_tag(title, broker)
        pending_items.append({
            "media_id": item["media_id"], "filename": filename,
            "title": title, "broker": broker, "tags": tags
        })

    print(f"   ✅ 待处理识别: {len(pending_items)} 条")
    return pending_items, scan_ok, "; ".join(scan_errors)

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
    # v4.1.1: 多div结构 + 真实换行（修复字面\n不换行问题）
    elements = [
        {"tag": "div", "text": {"tag": "lark_md", "content": f"📊 **批次 {batch_date}**\n新增研报 {count} 条 | 平均分 {avg_score} | 最高 {max_score}"}},
        {"tag": "hr"},
    ]
    for item in sorted_items[:3]:
        tags_str = " ".join([f"#{t}" for t in item["tags"]])
        kw_str = " ".join(item.get("keywords", [])[:4])
        elements.append({"tag": "div", "text": {"tag": "lark_md", "content": f"⭐ **{item['total']}/10** {item['title']}\n{item.get('broker', '')}｜{tags_str}\n🔑 {kw_str}"}})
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

def tag_item_in_kb(media_id, tag):
    """给知识库条目打真实标签（与手动入库 tag_add 规则一致）
    返回 True/False；标签不存在时自动创建，重复打不报错"""
    data = {
        "knowledge_base_id": KB_ID,
        "item_id": media_id,
        "tag_name": tag,
    }
    result = _api_call("wiki/v1/tag_add", data)
    return result.get("code") == 0


def apply_tags_to_kb(items):
    """批量写入真实标签到知识库（v4.0.2 新增）
    - 与手动入库SOP的 tag_add 一致
    - 0.3s 间隔防频控
    - 失败不阻断入库（打印警告，可后续补打）"""
    print("🏷️  写入真实标签到知识库...")
    ok_count = fail_count = 0
    for item in items:
        media_id = item.get("media_id", "")
        if not media_id:
            continue
        for tag in item.get("tags", []):
            ok = tag_item_in_kb(media_id, tag)
            if ok:
                ok_count += 1
                print(f"  ✅ tag_add: {item['title'][:22]}... → #{tag}")
            else:
                fail_count += 1
                print(f"  ❌ tag_add失败: {item['title'][:22]}... → #{tag}")
            time.sleep(0.3)
    print(f"  📊 标签写入完成: 成功 {ok_count} 条, 失败 {fail_count} 条")
    if fail_count:
        print("  ⚠️  部分标签写入失败（不影响入库，可后续补打）")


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

    # v4.0.2: 同步写入真实标签到知识库（与手动入库SOP对齐）
    apply_tags_to_kb(items)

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


# ========== v3.0.2 新增：随机回顾功能 ==========

def sync_kb_index(file_items):
    """把本次全库扫描结果同步进 kb_index.json（v1.2）
    - 确保新上传的文件及时进入随机回顾池（无需手工重建索引）
    - 电子书（tags 含「书籍」）不纳入研报回顾池
    - 返回新增条目数
    """
    if not file_items:
        print("⚠️  无文件数据，跳过索引同步（保留既有索引）")
        return 0
    try:
        old_ids = set()
        if os.path.exists(KB_INDEX_FILE):
            try:
                with open(KB_INDEX_FILE, "r", encoding="utf-8") as f:
                    old_ids = {r.get("media_id") for r in json.load(f).get("reports", [])}
            except Exception:
                old_ids = set()

        reports = []
        for it in file_items:
            tags = it.get("tags") or []
            if "书籍" in tags:
                continue
            if not it.get("media_id"):
                continue
            reports.append({
                "title": it.get("title", ""),
                "media_id": it.get("media_id", ""),
                "media_type": it.get("media_type"),
                "tags": tags,
            })

        new_ids = {r["media_id"] for r in reports}
        added = len(new_ids - old_ids)
        index = {
            "version": "1.2",
            "generated_at": datetime.now().strftime("%Y-%m-%d"),
            "total": len(reports),
            "reports": reports,
        }
        with open(KB_INDEX_FILE, "w", encoding="utf-8") as f:
            json.dump(index, f, indent=2, ensure_ascii=False)
        print(f"🔄 索引已同步: {len(reports)} 条研报（本次新增 {added} 条）")
        return added
    except Exception as e:
        print(f"⚠️  索引同步失败: {e}")
        return 0


def load_reviewed_ids():
    """加载已回顾 media_id（用于全库轮巡去重）"""
    if os.path.exists(REVIEWED_FILE):
        try:
            with open(REVIEWED_FILE, "r", encoding="utf-8") as f:
                return set(json.load(f))
        except Exception:
            return set()
    return set()


def save_reviewed_ids(ids):
    os.makedirs(os.path.dirname(REVIEWED_FILE), exist_ok=True)
    with open(REVIEWED_FILE, "w", encoding="utf-8") as f:
        json.dump(sorted(ids), f, indent=2, ensure_ascii=False)


def load_kb_index():
    """加载本地知识库索引（kb_index.json）"""
    if not os.path.exists(KB_INDEX_FILE):
        print(f"⚠️  kb_index.json 不存在（{KB_INDEX_FILE}）")
        return None
    try:
        with open(KB_INDEX_FILE, "r", encoding="utf-8") as f:
            index = json.load(f)
        reports = index.get("reports", [])
        if not reports:
            print("⚠️  kb_index.json 中 reports 为空")
            return None
        print(f"📚 本地索引已加载：{len(reports)} 条研报")
        return reports
    except Exception as e:
        print(f"⚠️  加载 kb_index.json 失败: {e}")
        return None


def random_review_one():
    """
    从 kb_index.json 随机抽取一条研报做回顾
    返回: dict 包含 title, broker, tags, keywords, dims, total, summary, review_content
    或 None（无法获取）
    """
    reports = load_kb_index()
    if not reports:
        return None

    # 只回顾研报（排除电子书）
    reports = [r for r in reports if "书籍" not in (r.get("tags") or [])]
    if not reports:
        return None

    # 全库轮巡：优先抽未回顾过的；全部轮完后提示并开启新一轮
    reviewed = load_reviewed_ids()
    pool = [r for r in reports if r.get("media_id") not in reviewed]
    round_completed = False
    if not pool:
        round_completed = True
        reviewed = set()
        pool = reports
        print(f"🔄 全库 {len(reports)} 条已全部回顾一轮，开启新一轮随机")

    # 随机选一条
    chosen = random.choice(pool)
    raw_title = chosen.get("title", "")
    media_id = chosen.get("media_id", "")
    media_type = chosen.get("media_type", 0)

    # 用 parse_filename 解析出处和干净标题（处理PDF文件名格式）
    broker, clean_title = parse_filename(raw_title)
    title = clean_title if clean_title else raw_title

    print(f"\n🎲 随机抽中: {title}")
    print(f"   出处: {broker} | media_id: {media_id[:24]}...")

    # 自动打标签（LLM语义分类→降级关键词匹配，与入库链路一致）
    tags = auto_tag(title, broker)

    # 提取关键词
    keywords = extract_keywords(title)

    # 五维评分
    dims, total = score_one(title, tags, keywords)

    # 生成内容简介（500字左右）
    review_content = generate_review_summary(title, broker, tags, dims)

    # 短摘要（用于展示）
    short_summary = review_content[:80] + "..." if len(review_content) > 80 else review_content

    # 记录已回顾（全库轮巡去重）
    if media_id:
        reviewed.add(media_id)
        save_reviewed_ids(reviewed)
        print(f"   轮巡进度: {len(reviewed)}/{len(reports)}")

    return {
        "title": title,
        "media_id": media_id,
        "broker": broker,
        "tags": tags,
        "keywords": keywords,
        "dims": dims,
        "total": total,
        "summary": short_summary,
        "review_content": review_content,
        "round_completed": round_completed,
        "round_total": len(reports),
    }


def generate_review_summary(title, broker, tags, dims=None):
    """
    生成500字左右（400-600字）的深度内容简介
    优先使用 DeepSeek LLM 生成，fallback 到增强模板
    """
    tag_str = "、".join(tags) if tags else "金融"
    if dims is None:
        dims, _ = score_one(title, tags)

    best_dim = max(dims, key=dims.get)
    dim_names = {"depth": "深度分析", "data": "数据支撑", "logic": "逻辑推演",
                  "practical": "实践价值", "innovation": "创新性"}
    best_dim_name = dim_names.get(best_dim, best_dim)
    avg_score = round(sum(dims.values()) / len(dims), 1)

    # 优先使用 DeepSeek LLM 生成
    deepseek_key = os.environ.get("DEEPSEEK_API_KEY", "")
    if deepseek_key:
        result = _generate_with_llm(title, broker, tag_str, best_dim_name, avg_score, deepseek_key)
        if result and 250 <= len(result) <= 500:
            return result

    # fallback：增强模板（500字左右）
    return _generate_template_fallback(title, broker, tag_str, best_dim_name, avg_score, dims, best_dim)


def _generate_with_llm(title, broker, tag_str, best_dim_name, avg_score, api_key):
    """调用 DeepSeek 生成500字左右深度内容简介"""
    prompt = (
        "你是一名金融投研领域的专业分析师。请基于以下研报信息，撰写一篇深度内容简介。\n\n"
        "要求：\n"
        "1. 深入分析该研究的核心内容与方法论\n"
        "2. 不浮于表面，要有实质性的见解和推演\n"
        "3. 结合所属领域背景，点出研究的定位与价值\n"
        "4. 语言专业但不晦涩，有可读性\n"
        "5. 字数控制在400-600字之间\n\n"
        f"标题：{title}\n"
        f"出处：{broker}\n"
        f"所属领域：{tag_str}\n"
        f"五维评分：{best_dim_name}维度表现突出，总分{avg_score}/10\n\n"
        "请直接输出简介内容，不要加标题前缀。"
    )

    payload = json.dumps({
        "model": "deepseek-chat",
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 800,
        "temperature": 0.7,
    }).encode("utf-8")

    req = urllib_request.Request(
        "https://api.deepseek.com/v1/chat/completions",
        data=payload,
        method="POST"
    )
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", f"Bearer {api_key}")

    try:
        with urllib_request.urlopen(req, timeout=30) as resp:
            result = json.loads(resp.read().decode("utf-8"))
            content = result.get("choices", [{}])[0].get("message", {}).get("content", "")
            if content:
                print(f"  🤖 DeepSeek 生成简介：{len(content)}字")
                return content.strip()
    except Exception as e:
        print(f"  ⚠️ DeepSeek 调用失败: {e}")

    return None


def _generate_template_fallback(title, broker, tag_str, best_dim_name, avg_score, dims, best_dim):
    """增强模板：生成500字左右的简介（DeepSeek不可用时的降级方案）"""
    parts = []
    t_clean = title.replace(".pdf", "").replace(".PDF", "").replace("_纪要", "").strip()

    # 第1段：研究背景与定位（80-100字）
    source_info = f"这篇来自**{broker}**的{'研报' if broker != '知识库' else '文章'}"
    parts.append(f"{source_info}聚焦**{tag_str}**领域，是其研究方向的重要补充与延伸。")

    # 第2段：核心内容与方法（120-150字）
    if "基于" in t_clean:
        after = t_clean.split("基于", 1)[1]
        method = after.split("的", 1)[0] if "的" in after else after[:20]
        topic = t_clean.split("基于", 1)[0].strip().rstrip("：:").rstrip("，,")
        if len(topic) > 25:
            topic = topic[-20:]
        parts.append(f"该研究以**{method}**作为核心分析工具，围绕{topic}方向展开深入探讨。"
                     f"在方法论层面，研究者不仅关注了模型构建的完备性，还通过多维度实证检验验证了方法的稳健性。"
                     f"研究过程中充分考虑了{tag_str}领域特有的数据特征与业务约束，使得结论更具现实参考价值。")
    elif "研究" in t_clean or "分析" in t_clean:
        topic = t_clean.replace("研究", "").replace("分析", "").strip().lstrip("：:").lstrip("，,")[:35]
        parts.append(f"该研究对{topic}等核心问题进行了系统性的梳理与深度分析。"
                     f"研究者综合运用{tag_str}领域的主流方法论，从理论框架搭建、实证数据检验到策略效果评估，"
                     f"形成了完整的研究闭环。其分析框架不仅涵盖了传统的评估维度，还引入了若干创新性的视角。")
    elif "策略" in t_clean or "因子" in t_clean:
        parts.append(f"该研究专注于{t_clean[:35]}方向，从{tag_str}视角构建了系统化的投资框架。"
                     f"研究涵盖了从因子构建、信号合成到组合优化的全流程，并在多个市场环境下进行了回测验证。"
                     f"值得注意的是，该研究在策略设计上考虑了实际交易中的冲击成本与流动性约束，"
                     f"这使得研究结论对实战投资具有更强的指导意义。")
    elif "模型" in t_clean or "框架" in t_clean or "系统" in t_clean:
        parts.append(f"该研究提出了{t_clean[:35]}相关的分析方法框架。"
                     f"在传统{tag_str}方法论基础上进行了改进与创新，通过对比实验揭示了不同方法在不同市场环境下的适用边界。"
                     f"研究者从理论推导和实证检验两个方向交叉验证，确保结论的可靠性。")
    elif any(kw in t_clean for kw in ["AI", "智能", "大模型", "深度学习", "机器学习", "GPT", "LLM"]):
        parts.append(f"该研究将前沿AI技术与传统{tag_str}方法相结合，探索了{t_clean[:40]}方向。"
                     f"研究者不仅关注了模型预测精度的提升，更深入分析了AI方法相对于传统量化模型的增量贡献与适用场景。"
                     f"研究发现，AI技术在处理非结构化数据和捕捉非线性关系方面具有显著优势，"
                     f"但同时也需要警惕过拟合与模型可解释性等潜在问题。")
    else:
        parts.append(f"该研究属于**{tag_str}**方向的最新探索，对{t_clean[:40]}等主题进行了系统性的分析与讨论。"
                     f"研究者基于扎实的理论基础，结合定量分析方法，对该领域的关键问题做了深入剖析。"
                     f"研究的贡献不仅在于方法层面的创新，更在于为后续研究提供了可借鉴的分析范式。")

    # 第3段：价值与定位（80-100字）
    parts.append(
        f"\n五维评分显示，该条目在**{best_dim_name}**维度表现最为突出（{dims[best_dim]:.1f}/10），"
        f"综合评分 **{avg_score}/10**。对于关注{tag_str}领域的从业者与研究者而言，"
        f"这篇{'研报' if broker != '知识库' else '文章'}提供了有价值的参考与启发。"
    )

    full_text = "".join(parts)

    # 控制在500字左右
    if len(full_text) > 410:
        cut = 380
        while cut < len(full_text) and cut < 410:
            if full_text[cut] in "。！？\n":
                full_text = full_text[:cut+1]
                break
            cut += 1
        if len(full_text) > 410:
            full_text = full_text[:397] + "。"

    if len(full_text) < 300:
        extra = (
            f"该方法在{tag_str}领域具有较好的适用性与扩展性，其分析逻辑与实证结论"
            f"为相关研究与投资决策提供了有价值的参考坐标。"
        )
        full_text += extra

    return full_text


def send_feishu_review(item, scan_warn=None):
    """
    推送随机回顾卡片到飞书（v4.1.1: 多div结构 + 真实换行，修复字面\\n不换行）
    item 包含: title, broker, tags, keywords, dims, total, review_content
    scan_warn: 可选，扫描异常警示文案（如"⚠️ 全库扫描失败..."），显示在卡片顶部
    """
    if not FEISHU_WEBHOOK:
        print("⚠️  FEISHU_WEBHOOK 未配置，跳过推送")
        return

    today = datetime.now().strftime("%Y-%m-%d")
    title = item["title"]
    broker = item["broker"]
    tags = item["tags"]
    keywords = item["keywords"]
    dims = item["dims"]
    total = item["total"]
    review_content = item["review_content"]

    tags_str = " ".join([f"#{t}" for t in tags])
    kw_str = " ".join(keywords[:5]) if keywords else "无"

    elements = []

    # 扫描异常警示（置顶显示）
    if scan_warn:
        elements.append({"tag": "div", "text": {"tag": "lark_md", "content": f"⚠️ {scan_warn}"}})
        elements.append({"tag": "hr"})

    # 全库轮巡完成提示
    if item.get("round_completed"):
        elements.append({"tag": "div", "text": {"tag": "lark_md", "content": f"🔄 **全库轮巡完成**：{item.get('round_total', 0)} 条已全部回顾一轮，现开启新一轮随机回顾。"}})
        elements.append({"tag": "hr"})

    # 标题 + 出处
    elements.append({"tag": "div", "text": {"tag": "lark_md", "content": f"📄 **{title}**\n🏢 {broker}"}})
    elements.append({"tag": "hr"})

    # 评分 + 归类 + 关键词
    elements.append({"tag": "div", "text": {"tag": "lark_md", "content": (
        f"⭐ **{total}/10**（深{dims['depth']} | 数{dims['data']} | 逻{dims['logic']} | 实{dims['practical']} | 创{dims['innovation']}）\n"
        f"🏷️ {tags_str}\n"
        f"🔑 {kw_str}"
    )}})
    elements.append({"tag": "hr"})

    # 内容简介（完整展示，不截断）
    elements.append({"tag": "div", "text": {"tag": "lark_md", "content": f"📝 **内容简介**：\n{review_content}"}})
    elements.append({"tag": "hr"})

    # 底部说明（扫描失败时文案不同）
    bottom = "📊 今日无新增研报，这条回顾帮你温故知新"
    if scan_warn:
        bottom = "⚠️ 扫描异常，本次为随机回顾兜底"
    elements.append({"tag": "div", "text": {"tag": "lark_md", "content": bottom}})

    msg = {
        "msg_type": "interactive",
        "card": {
            "header": {
                "title": {"tag": "plain_text", "content": f"📚 知识库随机回顾 - {today}"},
                "template": "indigo"
            },
            "elements": elements
        }
    }

    data = json.dumps(msg).encode("utf-8")
    req = urllib_request.Request(FEISHU_WEBHOOK, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib_request.urlopen(req, timeout=10) as resp:
            print(f"✅ 飞书随机回顾已推送")
    except Exception as e:
        print(f"⚠️ 飞书推送失败: {e}")


def send_feishu_alert(reason):
    """扫描/入库失败告警（红色卡片）"""
    if not FEISHU_WEBHOOK:
        print("⚠️  FEISHU_WEBHOOK 未配置，跳过告警")
        return
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    elements = [
        {"tag": "div", "text": {"tag": "lark_md", "content": f"**失败时间**：{now}\n**失败原因**：{reason}"}},
        {"tag": "hr"},
        {"tag": "div", "text": {"tag": "lark_md", "content": (
            "全库扫描未完成，本次**未执行入库与回顾**。\n\n"
            "**排查建议**：\n"
            "1. 检查 GitHub Secrets 的 `IMA_OPENAPI_CLIENTID` / `IMA_OPENAPI_APIKEY` 是否有效\n"
            "2. 确认知识库 kb_id 是否为最新格式（ima_kb_XXXXXXXX）\n"
            "3. 查看 Actions 运行日志定位具体接口错误"
        )}},
    ]
    msg = {"msg_type": "interactive", "card": {
        "header": {"title": {"tag": "plain_text", "content": "🚨 知识库每日盘点失败"}, "template": "red"},
        "elements": elements}}
    data = json.dumps(msg).encode("utf-8")
    req = urllib_request.Request(FEISHU_WEBHOOK, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib_request.urlopen(req, timeout=10) as resp:
            print("🚨 飞书告警已发送")
    except Exception as e:
        print(f"⚠️ 飞书告警发送失败: {e}")


# ========== 主入口 ==========

# 保护阈值：daily 模式待处理条目超过该值，判定为"存量未补打"，降级只打标签不追加周笔记
BACKFILL_THRESHOLD = 20


def run_backfill():
    """方案C：手动标签补打命令（python3 daily_inventory.py --backfill）
    全库无标签条目 → 分类 → tag_add 写入
    明确不做：评分/周笔记追加/日报推送（避免污染周归档）"""
    print("🏷️  知识库标签补打（backfill）开始...")
    pending, scan_ok, scan_error = scan_untagged_items()
    if not scan_ok:
        print(f"❌ 全库扫描失败: {scan_error}")
        sys.exit(1)
    if not pending:
        print("✅ 全部条目已有标签，无需补打")
        return
    print(f"📊 待补打: {len(pending)} 条（仅打标签，不追加周笔记/不推日报）")
    for it in pending[:8]:
        print(f"  - {it['title'][:42]} | {it['broker']} | {it['tags']}")
    if len(pending) > 8:
        print(f"  ... 等 {len(pending)} 条")
    apply_tags_to_kb(pending)
    print("✅ backfill 完成")


def main():
    # 方案C：手动补打命令
    if "--backfill" in sys.argv[1:]:
        run_backfill()
        return

    print("📊 每日盘点开始...")
    pending_items, scan_ok, scan_error = scan_untagged_items()

    # 扫描失败 → 红色告警 + 非零退出（避免 Actions 伪成功）
    if not scan_ok:
        print(f"❌ 全库扫描失败（{scan_error}）")
        send_feishu_alert(scan_error or "全库扫描失败（未知原因）")
        print("❌ 执行终止：已发送告警")
        sys.exit(1)

    # 无待处理 → 正常随机回顾
    if not pending_items:
        print("📭 今日无待处理条目，进入随机回顾模式")
        review_item = random_review_one()
        if review_item:
            send_feishu_review(review_item)
            print("✅ 随机回顾已推送")
        else:
            print("⚠️  无法获取回顾条目，跳过")
        print("✅ 执行完成")
        sys.exit(0)

    # 保护：待处理过多 → 存量未补打，降级仅打标签（不追加周笔记/不推日报）
    if len(pending_items) > BACKFILL_THRESHOLD:
        print(f"⚠️  待处理条目过多（{len(pending_items)}条 > {BACKFILL_THRESHOLD}），判定为存量未补打")
        print("   降级：仅补打标签，不追加周笔记/不推日报")
        print(f"   提示：可手动运行 python3 daily_inventory.py --backfill 补打")
        apply_tags_to_kb(pending_items)
        print("✅ 执行完成（降级模式）")
        sys.exit(0)

    # ✅ 正常入库流程
    batch_date = datetime.now().strftime("%Y-%m-%d")
    print(f"📅 当前批次日期: {batch_date}")

    success = process_batch(pending_items, batch_date)

    if success:
        media_ids = [item["media_id"] for item in pending_items]
        save_known_items(media_ids)
        print("✅ 全部完成！")
    else:
        print("❌ 处理失败")
        sys.exit(1)


if __name__ == "__main__":
    main()
