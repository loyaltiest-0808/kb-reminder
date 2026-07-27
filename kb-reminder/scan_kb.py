#!/usr/bin/env python3
"""
全量扫描知识库 - 递归遍历所有文件夹，生成 kb_index.json
=========================================================
使用 IMA OpenAPI (v1/get_knowledge_list) 递归扫描知识库所有文件夹，
提取所有文件（media_type != 99）并生成索引文件。

API 响应结构:
  {
    "code": 0,
    "msg": "success",
    "data": {
      "knowledge_list": [...],
      "is_end": true/false,
      "next_cursor": "...",
      "current_path": [...]
    }
  }
  - media_type=99 表示文件夹
  - 分页: is_end=false 时使用 next_cursor 获取下一页
"""
import json
import os
import sys
import time
from datetime import date
from urllib import request as urllib_request
from urllib.error import URLError, HTTPError

# ============ 配置 ============
KB_ID = "28RoKuOA8h1pcBxomcac8BUYQF0lqvuxeNQ1X3dtbu0="
API_URL = "https://ima.qq.com/openapi/wiki/v1/get_knowledge_list"
LIMIT = 50  # 每次请求最大条数

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
OUTPUT_FILE = os.path.join(SCRIPT_DIR, "kb_index.json")

CLIENT_ID = os.environ.get("IMA_OPENAPI_CLIENTID", "")
API_KEY = os.environ.get("IMA_OPENAPI_APIKEY", "")

if not CLIENT_ID or not API_KEY:
    print("❌ 环境变量 IMA_OPENAPI_CLIENTID 或 IMA_OPENAPI_APIKEY 未设置")
    sys.exit(1)


def build_headers():
    return {
        "ima-openapi-clientid": CLIENT_ID,
        "ima-openapi-apikey": API_KEY,
        "Content-Type": "application/json",
    }


def call_api(cursor="", folder_id=""):
    """调用知识库列表 API，返回解析后的 JSON 响应"""
    payload = {
        "knowledge_base_id": KB_ID,
        "cursor": cursor,
        "limit": LIMIT,
        "folder_id": folder_id,
    }
    data_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib_request.Request(API_URL, data=data_bytes, headers=build_headers(), method="POST")

    try:
        with urllib_request.urlopen(req, timeout=60) as resp:
            body = resp.read().decode("utf-8")
            result = json.loads(body)
            return result
    except HTTPError as e:
        print(f"❌ HTTP 错误: {e.code} - {e.reason}")
        try:
            detail = e.read().decode("utf-8")
            print(f"   响应: {detail}")
        except Exception:
            pass
        return None
    except URLError as e:
        print(f"❌ 网络错误: {e.reason}")
        return None
    except json.JSONDecodeError as e:
        print(f"❌ JSON 解析错误: {e}")
        return None


def fetch_all_items_in_folder(folder_id="", folder_path="根目录"):
    """
    获取指定文件夹下的所有条目（处理分页）。
    返回 (files, sub_folders)
      - files: 该文件夹下所有文件（media_type != 99）
      - sub_folders: 子文件夹信息 [{"id":..., "name":..., "path":...}]
    """
    all_items = []
    all_sub_folders = []
    cursor = ""
    page = 0

    print(f"📂 扫描: {folder_path} (folder_id={folder_id or '根'})")

    while True:
        page += 1
        print(f"   📄 第 {page} 页 (cursor={cursor or '起始'})...")

        resp = call_api(cursor=cursor, folder_id=folder_id)
        if resp is None:
            print(f"   ⚠️  API 返回空，中断扫描")
            break

        code = resp.get("code")
        if code != 0:
            print(f"   ⚠️  API 错误: code={code}, msg={resp.get('msg','')}")
            break

        data = resp.get("data", {})
        items = data.get("knowledge_list", [])

        if not items:
            print(f"   ℹ️  本页无数据，扫描完成")
            break

        for item in items:
            media_type = item.get("media_type")
            title = item.get("title", "未知标题")
            media_id = item.get("media_id", "")
            tags = item.get("tags", [])

            if media_type == 99:
                all_sub_folders.append({
                    "id": media_id,
                    "name": title,
                    "path": f"{folder_path} / {title}",
                })
                print(f"   📁  文件夹: {title}")
            else:
                all_items.append({
                    "title": title,
                    "media_id": media_id,
                    "media_type": media_type,
                    "folder_path": folder_path,
                    "tags": tags,
                })
                short_title = title[:60] + "..." if len(title) > 60 else title
                tag_info = f" [{', '.join(tags)}]" if tags else ""
                print(f"   📄  {short_title} (type={media_type}){tag_info}")

        # 分页判断
        is_end = data.get("is_end", True)
        next_cursor = data.get("next_cursor", "")

        if is_end or not next_cursor:
            print(f"   ✅ 分页结束 (is_end={is_end})")
            break

        cursor = next_cursor
        time.sleep(0.05)  # 避免请求过快

    return all_items, all_sub_folders


def build_folder_order(files, folder_stats):
    """
    按以下优先级排序文件：
    1. 根目录（folder_path == "根目录"）
    2. 含 Downloads/downloads/下载 的文件夹
    3. 其他文件夹（按路径字母序）
    """
    def sort_key(f):
        fp = f.get("folder_path", "")
        if fp == "根目录":
            return (0, "")
        elif "Downloads" in fp or "downloads" in fp or "下载" in fp:
            return (1, fp)
        else:
            return (2, fp)

    # 统计各文件夹文件数
    folder_counts = {}
    for f in files:
        fp = f.get("folder_path", "根目录")
        folder_counts[fp] = folder_counts.get(fp, 0) + 1
    folder_stats.update(folder_counts)

    return sorted(files, key=sort_key)


def main():
    print("=" * 60)
    print("📡 全量扫描知识库")
    print(f"   KB ID: {KB_ID}")
    print(f"   API:   {API_URL}")
    print(f"   输出:  {OUTPUT_FILE}")
    print("=" * 60)

    # === 第一步：扫描根目录 ===
    root_files, root_sub_folders = fetch_all_items_in_folder(
        folder_id="", folder_path="根目录"
    )

    all_files = list(root_files)
    # 扫描到的所有文件夹（用于递归遍历）
    folder_queue = list(root_sub_folders)
    all_folders = list(root_sub_folders)

    # === 第二步：递归扫描所有子文件夹 ===
    scanned_folder_ids = set()

    while folder_queue:
        folder = folder_queue.pop(0)
        fid = folder["id"]
        fpath = folder["path"]

        if fid in scanned_folder_ids:
            continue
        scanned_folder_ids.add(fid)

        f_files, f_sub_folders = fetch_all_items_in_folder(
            folder_id=fid, folder_path=fpath
        )
        all_files.extend(f_files)

        # 将新发现的子文件夹加入队列
        for sf in f_sub_folders:
            if sf["id"] not in scanned_folder_ids:
                folder_queue.append(sf)
                all_folders.append(sf)

    # === 第三步：排序 ===
    folder_stats = {}
    sorted_files = build_folder_order(all_files, folder_stats)

    # === 第四步：生成索引文件 ===
    today_str = date.today().isoformat()
    
    # 统计有标签的文件
    tagged_count = sum(1 for f in sorted_files if f.get("tags"))
    
    index_data = {
        "version": "1.1",
        "generated_at": today_str,
        "total": len(sorted_files),
        "reports": [
            {"title": f["title"], "media_id": f["media_id"], "media_type": f["media_type"]}
            for f in sorted_files
        ],
    }

    os.makedirs(os.path.dirname(OUTPUT_FILE), exist_ok=True)
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(index_data, f, indent=2, ensure_ascii=False)

    # === 统计输出 ===
    print("\n" + "=" * 60)
    print("📊 扫描统计")
    print("=" * 60)
    print(f"📁 总文件夹数:     {len(all_folders)}")
    print(f"📄 总文件数:       {len(sorted_files)}")
    print(f"🏷️  有标签文件数:  {tagged_count}")
    print(f"📝 索引已写入:     {OUTPUT_FILE}")
    print()

    # 各文件夹文件数
    print("📂 各文件夹文件数:")
    # 排序：根目录 -> Downloads -> 其他
    sorted_folders = sorted(
        folder_stats.items(),
        key=lambda x: (
            0 if x[0] == "根目录"
            else 1 if "Downloads" in x[0] or "下载" in x[0] or "downloads" in x[0]
            else 2,
            x[0],
        ),
    )
    for fp, count in sorted_folders:
        print(f"   {fp}: {count} 个文件")

    # 文件类型分布
    type_counts = {}
    for f in sorted_files:
        mt = f["media_type"]
        type_counts[mt] = type_counts.get(mt, 0) + 1
    print(f"\n📋 文件类型分布:")
    type_name_map = {1: "PDF", 6: "公众号文章", 7: "Markdown", 99: "文件夹"}
    for mt, count in sorted(type_counts.items()):
        tname = type_name_map.get(mt, f"未知({mt})")
        print(f"   {tname}: {count} 个")

    print(f"\n✅ 扫描完成！共 {len(sorted_files)} 个文件，{tagged_count} 个有标签")
    return sorted_files, all_folders


if __name__ == "__main__":
    main()
