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
import random
import subprocess
from datetime import datetime, timedelta
from urllib import request as urllib_request
from scoring import score_one, render_score_card, extract_keywords, extract_summary
from note_api import append_doc, search_note_by_title, list_notes, create_blank_weekly_note
from config.constants import FOLDER_WEEKLY_ARCHIVE, NOTE_DAILY_LOG, BROKER_MAP, TAG_BASE, KB_ID

STATE_FILE = "state/current_week_note_id"
KNOWN_ITEMS_FILE = "state/known_items.json"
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


# ========== v3.0.2 新增：随机回顾功能 ==========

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

    # 随机选一条
    chosen = random.choice(reports)
    raw_title = chosen.get("title", "")
    media_id = chosen.get("media_id", "")
    media_type = chosen.get("media_type", 0)

    # 用 parse_filename 解析出处和干净标题（处理PDF文件名格式）
    broker, clean_title = parse_filename(raw_title)
    title = clean_title if clean_title else raw_title

    print(f"\n🎲 随机抽中: {title}")
    print(f"   出处: {broker} | media_id: {media_id[:24]}...")

    # 自动打标签
    tags = auto_tag_by_title(title)

    # 提取关键词
    keywords = extract_keywords(title)

    # 五维评分
    dims, total = score_one(title, tags, keywords)

    # 生成内容简介（200-300字）
    review_content = generate_review_summary(title, broker, tags, dims)

    # 短摘要（用于展示）
    short_summary = review_content[:80] + "..." if len(review_content) > 80 else review_content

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
    }


def generate_review_summary(title, broker, tags, dims=None):
    """
    生成200-300字的内容简介
    基于标题和标签，生成自然语言段落
    """
    tag_str = "、".join(tags) if tags else "金融"
    if dims is None:
        dims, _ = score_one(title, tags)

    # 评分最高的维度
    best_dim = max(dims, key=dims.get)
    dim_names = {"depth": "深度分析", "data": "数据支撑", "logic": "逻辑推演",
                  "practical": "实践价值", "innovation": "创新性"}
    best_dim_name = dim_names.get(best_dim, best_dim)

    # 构建简介
    parts = []

    # 第1段：基本信息（60-80字）
    source_info = f"这篇来自**{broker}**的{'研报' if broker != '知识库' else '文章'}"
    parts.append(f"{source_info}属于**{tag_str}**领域。")

    # 第2段：内容展开（80-120字）
    t = title
    # 去除尾部扩展名干扰
    t_clean = t.replace(".pdf", "").replace(".PDF", "").replace("_纪要", "").strip()

    if "基于" in t_clean:
        # "基于XXX的YYY"结构
        after_jiyu = t_clean.split("基于", 1)[1]
        method_part = after_jiyu.split("的", 1)[0] if "的" in after_jiyu else after_jiyu[:20]
        topic_part = t_clean.split("基于", 1)[0].strip().rstrip("：:").rstrip("，,")
        if len(topic_part) > 30:
            topic_part = topic_part[-20:]
        parts.append(f"该研究以**{method_part}**为核心方法，围绕{topic_part}方向展开系统性探讨。")
        parts.append(f"在{tag_str}研究框架下，通过定量分析验证了方法的有效性，并提出了可落地的策略建议。")
    elif "研究" in t_clean or "分析" in t_clean:
        topic = t_clean.replace("研究", "").replace("分析", "").strip().lstrip("：:").lstrip("，,")[:30]
        parts.append(f"该研究对{topic}等方向进行了系统性梳理与深入分析。")
        parts.append(f"综合运用{tag_str}领域的方法论，从多维度考察了相关策略的表现与适用场景。")
    elif "应用" in t_clean or "实践" in t_clean:
        parts.append(f"该研究聚焦于{t_clean[:30]}等实践方向，探讨了前沿方法在量化投资中的应用效果。")
        parts.append(f"通过案例与数据验证，为{tag_str}领域提供了有价值的实践参考。")
    elif "策略" in t_clean or "因子" in t_clean:
        parts.append(f"该研究专注于{t_clean[:30]}方向，从{tag_str}视角构建了系统性的投资框架。")
        parts.append(f"内容涵盖因子构建、回测验证与组合优化等完整策略开发流程。")
    elif "模型" in t_clean or "框架" in t_clean or "系统" in t_clean:
        parts.append(f"该研究构建了{t_clean[:30]}相关的方法框架。")
        parts.append(f"在{tag_str}方法论基础上提出了改进方案，并通过实证数据验证了其有效性。")
    elif any(kw in t_clean for kw in ["AI", "智能", "大模型", "深度学习", "机器学习", "GPT", "LLM"]):
        parts.append(f"该研究将前沿AI技术（{t_clean[:40]}）引入金融投研领域。")
        parts.append(f"在{tag_str}场景下，探索了AI方法相对于传统量化模型的改进效果。")
    else:
        parts.append(f"该研究属于**{tag_str}**方向的最新成果，对{t_clean[:40]}等主题进行了系统探讨。")
        parts.append(f"在方法创新与实证检验维度均有扎实贡献，为相关研究者提供了有益参考。")

    # 第3段：价值总结（50-80字）
    parts.append(f"\n五维评分显示，该条目在**{best_dim_name}**维度表现突出（{dims[best_dim]:.1f}/10），"
                 f"整体评分 **{round(sum(dims.values())/len(dims), 1)}/10**。"
                 f"适合对{tag_str}领域感兴趣的读者深入阅读。")

    # 合并，控制200-300字
    full_text = "".join(parts)

    # 如果超过300字，截断到句号
    if len(full_text) > 300:
        cut = 280
        while cut < len(full_text) and cut < 310:
            if full_text[cut] in "。！？\n":
                full_text = full_text[:cut+1]
                break
            cut += 1
        if len(full_text) > 310:
            full_text = full_text[:297] + "。"

    # 如果少于200字，补一段
    if len(full_text) < 200:
        extra = (f"该方法在{tag_str}领域具有较好的适用性与扩展性，为从业者的研究与决策提供了有价值的参考框架。"
                 if "该研究" in full_text else
                 f"该方向在{tag_str}领域持续受到关注，相关研究成果不断涌现，为投资决策提供了丰富的量化工具与方法论支撑。")
        full_text += extra

    return full_text


def send_feishu_review(item):
    """
    推送随机回顾卡片到飞书
    item 包含: title, broker, tags, keywords, dims, total, review_content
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

    # 格式化工整的回顾卡片
    content = (
        f"📚 **知识库随机回顾** — {today}\\n\\n"
        f"📄 **标题**：{title}\\n"
        f"🏢 **出处**：{broker}\\n\\n"
        f"⭐ **评分**：{total}/10"
        f"（深{dims['depth']} | 数{dims['data']} | 逻{dims['logic']} | 实{dims['practical']} | 创{dims['innovation']}）\\n"
        f"🏷️ **归类**：{tags_str}\\n"
        f"🔑 **关键词**：{kw_str}\\n\\n"
        f"📝 **内容简介**：\\n"
        f"{review_content}\\n\\n"
        f"---\\n"
        f"📊 今日无新增研报，这条回顾帮你温故知新"
    )

    elements = [{"tag": "div", "text": {"tag": "lark_md", "content": content}}]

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


# ========== 主入口 ==========

if __name__ == "__main__":
    print("📊 每日盘点开始...")
    new_items = scan_whole_knowledge_base()

    if not new_items:
        # 🔄 v3.0.2 新增：无新增→随机回顾一条并推送
        print("📭 今日无新增研报，进入随机回顾模式")
        review_item = random_review_one()
        if review_item:
            send_feishu_review(review_item)
            print("✅ 随机回顾已推送")
        else:
            print("⚠️  无法获取回顾条目，跳过")
        print("✅ 执行完成")
        sys.exit(0)

    # ✅ 有新增→正常入库流程
    batch_date = datetime.now().strftime("%Y-%m-%d")
    print(f"📅 当前批次日期: {batch_date}")

    success = process_batch(new_items, batch_date)

    if success:
        media_ids = [item["media_id"] for item in new_items]
        save_known_items(media_ids)
        print("✅ 全部完成！")
    else:
        print("❌ 处理失败")
        sys.exit(1)
