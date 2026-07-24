"""五维评分模块 v3.0
升级日志：
- v2.1: TAG_BASE简单加成 + 进度条表格
- v3.0: v3c混合创新评分 + 手机友好无进度条表格（单字表头5列）
"""
from statistics import mean
from config.constants import TAG_BASE, TAG_INNOVATION_BASE, INNOVATION_KEYWORDS

BASE = 7.0


def get_innovation_baseline(tags):
    """获取标签对应的创新基线（v3c新增）"""
    if not tags:
        return 6.5
    return max(TAG_INNOVATION_BASE.get(t, 6.5) for t in tags)


def extract_innovation_signals(title, keywords, tags):
    """从标题+关键词+标签提取创新信号（v3c新增）"""
    score = 0
    matched = []

    # 1. 关键词匹配
    full_text = title + " " + " ".join(keywords)
    for kw, weight in INNOVATION_KEYWORDS.items():
        if kw in full_text or kw in title:
            score += weight
            matched.append(kw)

    # 2. 标签创新基线
    tag_base = get_innovation_baseline(tags)

    # 3. 系列号识别（惩罚后期系列）
    import re
    series_match = re.search(r'系列[（(]?(\d+)[）)]?', title)
    if series_match:
        series_num = int(series_match.group(1))
        if series_num > 5:
            score -= 0.5  # 系列号越大，创新性越低
        elif series_num > 10:
            score -= 1.0

    return tag_base + score, matched


def score_one(title, tags, keywords=None):
    """
    对单篇研报按五维规则计算评分（v3c升级版）
    返回: (dims_dict, total_score)
    """
    if keywords is None:
        keywords = []

    dims = {"depth": BASE, "data": BASE, "logic": BASE, "practical": BASE, "innovation": BASE}

    # 标签加成：多标签取 max
    tag_bonus = max((TAG_BASE.get(t, BASE) - BASE) for t in tags) if tags else 0
    for k in dims:
        dims[k] += tag_bonus

    t = title
    # 标题关键词加成
    if ("深度研究" in t) or ("专题" in t):
        dims["depth"] += 0.4
    if "学海拾珠" in t:
        dims["depth"] += 0.3
        dims["logic"] += 0.3
    if any(kw in t for kw in ["深度学习", "机器学习", "大模型", "AI", "GRU", "神经网络", "图谱"]):
        dims["innovation"] += 0.6
        dims["depth"] += 0.2
    if any(kw in t for kw in ["模型", "框架", "系统", "体系"]):
        dims["logic"] += 0.3
        dims["depth"] += 0.2
    if any(kw in t for kw in ["因子", "策略", "配置", "择时", "选股", "轮动"]):
        dims["practical"] += 0.3
    if any(kw in t for kw in ["回测", "实证", "研究", "应用"]):
        dims["data"] += 0.3
    if any(kw in t for kw in ["系列", "报告"]):
        dims["data"] += 0.2

    # ============ v3c 新增：混合创新评分 ============
    innovation_score, _ = extract_innovation_signals(title, keywords, tags)
    dims["innovation"] = innovation_score

    # 截断到 [1,10]
    for k in dims:
        dims[k] = round(max(1.0, min(10.0, dims[k])), 1)

    total = round(mean(dims.values()), 2)
    return dims, total


def render_score_card(num, title, broker, tags, keywords, dims, summary):
    """生成单篇研报的卡片化Markdown（v3.0新版，手机友好）
    
    变更说明：
    - 移除进度条（█░）
    - 改为单字表头5列紧凑表格（绝对不横向滚动）
    - 更紧凑的布局
    """
    total = round(mean(dims.values()), 2)

    card = f"""### 📄 №{num} {title}

⭐ 总分 {total} | 🏷️ 标签 {' / '.join(tags)} | 🔑 关键词 {'、'.join(keywords[:5]) if keywords else '无'}

|深|数|逻|实|创|
|---|---|---|---|---|
|{dims['depth']}|{dims['data']}|{dims['logic']}|{dims['practical']}|{dims['innovation']}|

📝 摘要 ({len(summary)}字)
> {summary}

---
"""
    return card


def extract_keywords(title):
    """从标题提取关键词（简单规则）"""
    keywords = []
    kw_list = ["大模型", "LLM", "深度学习", "机器学习", "因子", "策略", "轮动", "选股",
                "资产配置", "风险管理", "量化", "AI", "NLP", "回测", "框架", "体系",
               "学海拾珠", "事件驱动", "ETF", "组合构建", "Beta", "神经网络", "Transformer"]
    for kw in kw_list:
        if kw in title:
            keywords.append(kw)
    return keywords[:5]


def extract_summary(title, tags=None):
    """从标题和标签生成50-80字段落式概要"""
    if tags is None:
        tags = []

    tag_str = "、".join(tags) if tags else "金融"
    t = title

    # 尝试解析标题结构
    # 格式：XXX，基于YYY 或 XXX ——基于YYY
    main_part = t
    method_part = ""
    if "，" in t:
        parts = t.split("，", 1)
        main_part = parts[0]
        method_part = parts[1]
    elif "——" in t:
        parts = t.split("——", 1)
        main_part = parts[0]
        method_part = parts[1]
    elif "—" in t:
        parts = t.split("—", 1)
        main_part = parts[0]
        method_part = parts[1]

    # 构建概要
    if "基于" in t:
        # 标题含"基于"：本文围绕[方向]，基于[方法]进行系统性研究...
        parts = t.split("基于", 1)
        prefix = parts[0] if parts else t[:20]
        core = parts[1] if len(parts) > 1 else t[20:40]
        summary = f"本文围绕{prefix}方向，基于{core}方法进行系统性研究。从{tag_str}角度出发，为相关投资决策提供了定量分析支持与实证参考。"

    elif "如何" in t:
        summary = f"本文聚焦「{t}」这一核心问题，从{tag_str}维度进行了系统性探讨。通过构建量化分析框架，为实际投资场景提供了可落地的解决方案。"

    elif "研究" in t or "分析" in t:
        target = t.replace("研究", "").replace("分析", "")
        summary = f"本文对{target}领域进行了深入研究，综合运用{tag_str}方法论。通过系统性的实证检验，揭示了关键规律并提出了具操作性的投资策略建议。"

    elif "应用" in t or "实践" in t:
        summary = f"本文聚焦{t}方向，探讨了{tag_str}在实际金融场景中的应用方法与效果。通过案例与数据分析，验证了相关策略的有效性与局限性。"

    else:
        # 通用模板
        summary = f"本文属于{tag_str}方向的最新研究成果，系统探讨了{t}。通过多维度的定量分析与方法创新，为投资决策提供了富有价值的参考框架。"

    # 截断到50-80字
    if len(summary) < 50:
        summary += f"研究内容涵盖{tag_str}核心领域，具有较好的理论与实践参考价值。"
    if len(summary) > 80:
        # 找到第75个字左右的句号位置截断
        cut = 75
        while cut < len(summary) and cut < 82:
            if summary[cut] in "。！？":
                summary = summary[:cut+1]
                break
            cut += 1
        if len(summary) > 82:
            summary = summary[:78] + "。"

    return summary
