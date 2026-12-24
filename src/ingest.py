# -*- coding: utf-8 -*-
"""
FirstBoard (一板成真) — 阶段一：视频/图文种草硬件识别 (src/ingest.py)
=============================================================================
支持零基础小白随手丢入各种种草来源：
1. B站视频链接（`bilibili.com/video/BV...`、`av...`、`b23.tv` 短链或分享口令）：
   调用 B站公开 Web API 提取标题、简介、封面图、UP主标签、UP主置顶评论与高赞热门评论，
   并自动捕获简介/置顶评论中隐藏的 `oshwhub.com` 开源工程直达链接。
2. 微信公众号文章链接（`mp.weixin.qq.com/s/...`）：
   提取文章标题、摘要、正文硬件描述段落及文中开源链接。
3. 抖音分享口令/短链文本 或 纯小白模糊外观描述：
   清洗平台分享噪音，解决原作者没在文案写项目名的痛点（例如『刷到一个桌面透明小方块棱镜屏幕，里面有个太空人转圈显示天气，不知道叫啥』）。
4. 本地视频文件（`.mp4`/`.mov`/`.mkv`）：
   自动调用本机 `D:\\software\\ffmpeg\\bin\\ffmpeg.exe` 抽取关键帧辅助多模态识别。
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from bs4 import BeautifulSoup

from .llm_adapter import LLMAdapter

DEFAULT_FFMPEG_BIN = r"D:\software\ffmpeg\bin\ffmpeg.exe"

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}


@dataclass
class HardwareSeed:
    """阶段一输出的结构化『硬件种草种子』，直接喂给阶段二 `search_oshwhub`。"""

    source_type: str                           # bilibili | wechat | douyin | local_video | text
    raw_input: str                             # 用户原始输入
    inferred_project_name: str                 # 推断的标准硬件作品名称
    search_queries: List[str] = field(default_factory=list)       # 标准项目精确检索词候选
    visual_tags: List[str] = field(default_factory=list)          # 视觉效果与外观互动玩法标签（供近似兜底推荐）
    visual_traits: List[str] = field(default_factory=list)        # 小白可感知的外观/灯光/屏幕/交互特征说明
    core_modules: List[str] = field(default_factory=list)         # 推断的核心硬件模块线索
    extracted_title: str = ""                  # 提取到的视频/文章原始标题
    author_name: str = ""                      # UP主 / 公众号作者
    extracted_description: str = ""            # 简介或正文关键摘要
    extracted_tags: List[str] = field(default_factory=list)       # 视频标签
    top_comments: List[str] = field(default_factory=list)         # UP主置顶与高赞评论（常藏有项目名/开源地址）
    cover_or_frames: List[str] = field(default_factory=list)      # 封面图 URL 或本地关键帧路径
    direct_oshwhub_urls: List[str] = field(default_factory=list)  # 文案/评论中直接发现的立创开源广场链接
    is_compound_novel: bool = False            # 是否为多概念跨界幻想/冷门描述
    confidence: float = 0.75                   # 识别置信度
    llm_backend: str = "builtin_hardware_lexicon"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def extract_oshwhub_urls(text: str) -> List[str]:
    """从简介、置顶评论或文章正文中提取立创开源广场项目直达链接。"""
    if not text:
        return []
    matches = re.findall(
        r"https?://(?:www\.)?oshwhub\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)",
        text,
    )
    reserved_prefixes = {
        "explore/", "search/", "activities/", "article/", "page/", "fantasy/", "project/",
    }
    urls: List[str] = []
    for path in matches:
        path_clean = path.strip("/").rstrip(".,;，。；)）]")
        if any(path_clean.lower().startswith(p) for p in reserved_prefixes):
            continue
        full = f"https://oshwhub.com/{path_clean}"
        if full not in urls:
            urls.append(full)
    return urls


def extract_video_keyframes(
    video_path: str,
    out_dir: Optional[str] = None,
    max_frames: int = 3,
    ffmpeg_bin: str = DEFAULT_FFMPEG_BIN,
) -> List[str]:
    """使用本机 ffmpeg 对本地种草视频抽取代表性关键帧。"""
    vp = Path(video_path)
    if not vp.is_file():
        return []
    exe = ffmpeg_bin if Path(ffmpeg_bin).is_file() else "ffmpeg"
    target_dir = Path(out_dir) if out_dir else Path(tempfile.mkdtemp(prefix="firstboard_frames_"))
    target_dir.mkdir(parents=True, exist_ok=True)
    pattern = str(target_dir / "frame_%02d.jpg")

    cmd = [
        exe,
        "-hide_banner",
        "-loglevel", "error",
        "-y",
        "-i", str(vp),
        "-vf", "fps=1/2,scale='min(960,iw)':-2",
        "-frames:v", str(max(1, max_frames)),
        pattern,
    ]
    try:
        subprocess.run(cmd, check=True, timeout=20, capture_output=True)
    except Exception:
        return []
    frames = sorted(str(p) for p in target_dir.glob("frame_*.jpg") if p.stat().st_size > 0)
    return frames[:max_frames]


def _resolve_b23_short_url(url: str, timeout: float = 8.0) -> str:
    """解析 b23.tv 短链跳转到真实 bilibili.com 视频地址。"""
    try:
        resp = requests.get(
            url,
            headers={**BROWSER_HEADERS, "Referer": "https://www.bilibili.com/"},
            allow_redirects=True,
            timeout=timeout,
        )
        return resp.url or url
    except Exception:
        return url


def _ingest_bilibili(raw_input: str, url_or_bv: str) -> Dict[str, Any]:
    """通过 B站公开 Web API 提取视频标题、简介、标签、封面、UP主置顶及高赞评论。"""
    target = url_or_bv
    if "b23.tv/" in target.lower():
        m_short = re.search(r"https?://b23\.tv/[A-Za-z0-9_-]+", target)
        if m_short:
            target = _resolve_b23_short_url(m_short.group(0))

    bvid_match = re.search(r"(BV[0-9A-Za-z]{10})", target)
    aid_match = re.search(r"(?:av|/video/av)(\d+)", target, flags=re.I)

    params: Dict[str, Any] = {}
    if bvid_match:
        params["bvid"] = bvid_match.group(1)
    elif aid_match:
        params["aid"] = int(aid_match.group(1))
    else:
        return {"title": "", "desc": raw_input, "tags": [], "comments": [], "covers": [], "author": ""}

    headers = {**BROWSER_HEADERS, "Referer": "https://www.bilibili.com/"}
    session = requests.Session()
    session.headers.update(headers)

    title = ""
    desc = ""
    author = ""
    aid: Optional[int] = None
    bvid: str = params.get("bvid", "")
    covers: List[str] = []
    tags: List[str] = []
    comments: List[str] = []

    # 1. 视频基础信息 (view)
    try:
        r_view = session.get("https://api.bilibili.com/x/web-interface/view", params=params, timeout=10)
        v_json = r_view.json()
        if v_json.get("code") == 0 and v_json.get("data"):
            v_data = v_json["data"]
            title = (v_data.get("title") or "").strip()
            desc = (v_data.get("desc") or "").strip()
            dynamic_txt = (v_data.get("dynamic") or "").strip()
            if dynamic_txt and dynamic_txt not in desc:
                desc = f"{desc}\n{dynamic_txt}".strip()
            aid = v_data.get("aid")
            bvid = v_data.get("bvid") or bvid
            author = ((v_data.get("owner") or {}).get("name") or "").strip()
            pic = (v_data.get("pic") or "").strip()
            if pic:
                if pic.startswith("//"):
                    pic = "https:" + pic
                elif pic.startswith("http://"):
                    pic = "https://" + pic[len("http://"):]
                covers.append(pic)
    except Exception:
        pass

    # 2. 视频标签 (detail/tag)
    if bvid or aid:
        try:
            tag_params = {"bvid": bvid} if bvid else {"aid": aid}
            r_tag = session.get(
                "https://api.bilibili.com/x/web-interface/view/detail/tag",
                params=tag_params,
                timeout=8,
            )
            t_json = r_tag.json()
            if t_json.get("code") == 0 and isinstance(t_json.get("data"), list):
                for t in t_json["data"][:12]:
                    t_name = (t.get("tag_name") or "").strip()
                    if t_name:
                        tags.append(t_name)
        except Exception:
            pass

    # 3. 置顶评论 & 高赞热门评论 (x/v2/reply/main)
    if aid:
        try:
            r_rep = session.get(
                "https://api.bilibili.com/x/v2/reply/main",
                params={"type": 1, "oid": aid, "mode": 3},
                timeout=8,
            )
            rep_json = r_rep.json()
            if rep_json.get("code") == 0 and rep_json.get("data"):
                r_data = rep_json["data"]
                # UP主置顶评论（很多硬件UP主会把立创开源广场链接和型号放在置顶评论！）
                top_upper = (r_data.get("top") or {}).get("upper")
                if isinstance(top_upper, dict):
                    msg = ((top_upper.get("content") or {}).get("message") or "").strip()
                    if msg:
                        comments.append(f"[UP主置顶] {msg}")
                for item in (r_data.get("top_replies") or [])[:2]:
                    msg = ((item.get("content") or {}).get("message") or "").strip()
                    if msg and f"[UP主置顶] {msg}" not in comments:
                        comments.append(f"[置顶] {msg}")
                for item in (r_data.get("replies") or [])[:6]:
                    msg = ((item.get("content") or {}).get("message") or "").strip()
                    if msg:
                        comments.append(msg)
        except Exception:
            pass

    return {
        "title": title,
        "desc": desc,
        "author": author,
        "tags": tags,
        "comments": comments,
        "covers": covers,
    }


def _ingest_wechat_article(url: str) -> Dict[str, Any]:
    """解析微信公众号文章标题、摘要、正文关键硬件段落与图片。"""
    title = ""
    author = ""
    desc = ""
    covers: List[str] = []
    try:
        resp = requests.get(
            url,
            headers={**BROWSER_HEADERS, "Referer": "https://mp.weixin.qq.com/"},
            timeout=12,
        )
        resp.encoding = "utf-8"
        soup = BeautifulSoup(resp.text, "html.parser")

        og_title = soup.find("meta", property="og:title")
        h1_node = soup.find(id="activity-name")
        title = (
            (og_title.get("content") if og_title else "")
            or (h1_node.get_text(" ", strip=True) if h1_node else "")
        ).strip()

        author_node = soup.find(id="js_name")
        if author_node:
            author = author_node.get_text(" ", strip=True)

        og_img = soup.find("meta", property="og:image")
        if og_img and og_img.get("content"):
            covers.append(og_img["content"].strip())

        og_desc = soup.find("meta", property="og:description")
        meta_desc = (og_desc.get("content") if og_desc else "").strip()

        content_node = soup.find(id="js_content")
        body_text = ""
        if content_node:
            body_text = content_node.get_text("\n", strip=True)
            # 补充文中出现的所有超链接文本
            hrefs = [a.get("href", "") for a in content_node.find_all("a", href=True)]
            if hrefs:
                body_text += "\n" + "\n".join(hrefs)

        combined = "\n".join(p for p in (meta_desc, body_text) if p)
        # 截取前 2000 字 + 含硬件/开源关键词的核心句子，避免过长噪音
        hw_lines = [
            ln.strip()
            for ln in combined.splitlines()
            if any(
                k in ln.lower()
                for k in (
                    "oshwhub", "立创", "开源", "pcb", "esp32", "stm32", "屏幕", "电池",
                    "外壳", "3d打印", "bom", "固件", "原理图", "主控", "传感器", "棱镜", "辉光",
                )
            )
        ]
        desc = (combined[:1600] + "\n" + "\n".join(hw_lines[:15])).strip()
    except Exception as exc:
        desc = f"微信公众号链接解析降级 ({type(exc).__name__}): {url}"

    return {
        "title": title,
        "desc": desc,
        "author": author,
        "tags": [],
        "comments": [],
        "covers": covers,
    }


def _clean_douyin_share_text(raw: str) -> Tuple[str, List[str]]:
    """
    清洗抖音分享口令文案：
    例如：『7.43 复制打开抖音，看看【某某的作品】桌面透明小方块太空人天气时钟 #电子DIY #开源硬件 https://v.douyin.com/xxx/』
    注意：遵守安全规范，绝不绕过或破解任何平台反爬/验证码，仅清洗口令文本提取标题、话题标签。
    """
    text = raw.strip()
    hashtags = [t.strip("# ") for t in re.findall(r"#([\u4e00-\u9fa5A-Za-z0-9_-]{2,20})", text)]

    # 剥离抖音口令固定前后缀与乱码口令串
    cleaned = re.sub(r"^\d+\.\d+\s*[A-Za-z]{2,4}:/\s*(\d{2}/\d{2}\s*[A-Za-z@]+:/\s*)?", "", text)
    cleaned = re.sub(r"复制打开抖音，?看看【[^】]*】", " ", cleaned)
    cleaned = re.sub(r"长按复制此条消息，?打开抖音搜索，?查看TA的更多作品。?", " ", cleaned)
    cleaned = re.sub(r"https?://v\.douyin\.com/[A-Za-z0-9_-]+/?", " ", cleaned)
    cleaned = re.sub(r"https?://www\.douyin\.com/\S+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned or raw.strip(), hashtags


def ingest_hardware_seed(
    user_input: str,
    llm: Optional[LLMAdapter] = None,
) -> HardwareSeed:
    """
    阶段一主入口：输入 B站链接 / 微信公众号文章 / 抖音分享口令 / 本地视频路径 / 纯小白模糊外观描述，
    输出结构化 `HardwareSeed`。
    """
    raw = (user_input or "").strip()
    if not raw:
        raise ValueError("user_input 不能为空")

    adapter = llm or LLMAdapter()
    source_type = "text"
    title = ""
    author = ""
    desc = raw
    tags: List[str] = []
    comments: List[str] = []
    covers: List[str] = []

    # 1. 检测输入源类型并抓取上下文
    if os.path.isfile(raw) and Path(raw).suffix.lower() in {".mp4", ".mov", ".mkv", ".avi", ".webm"}:
        source_type = "local_video"
        title = Path(raw).stem
        desc = f"本地视频文件：{Path(raw).name}"
        covers = extract_video_keyframes(raw)
    elif re.search(r"(bilibili\.com/video/|b23\.tv/|^BV[0-9A-Za-z]{10}$)", raw, flags=re.I):
        source_type = "bilibili"
        info = _ingest_bilibili(raw, raw)
        title = info["title"]
        author = info["author"]
        desc = info["desc"] or raw
        tags = info["tags"]
        comments = info["comments"]
        covers = info["covers"]
    elif "mp.weixin.qq.com/s" in raw.lower():
        source_type = "wechat"
        m_wx = re.search(r"https?://mp\.weixin\.qq\.com/s[^\s\"'<>]*", raw)
        wx_url = m_wx.group(0) if m_wx else raw
        info = _ingest_wechat_article(wx_url)
        title = info["title"]
        author = info["author"]
        desc = info["desc"] or raw
        covers = info["covers"]
    elif "douyin.com" in raw.lower() or "复制打开抖音" in raw:
        source_type = "douyin"
        cleaned_caption, hashtags = _clean_douyin_share_text(raw)
        desc = cleaned_caption
        tags = hashtags

    # 2. 提取文案/简介/置顶评论中可能直接附带的立创开源广场链接
    all_text_blob = "\n".join([raw, title, desc, "\n".join(comments)])
    direct_urls = extract_oshwhub_urls(all_text_blob)

    # 3. 调用多模型适配层（或内置高精度硬件特征词典）推理项目候选词与视觉标签
    inferred = adapter.infer_hardware_seed(
        raw_text=desc,
        title=title,
        tags=tags,
        comments=comments,
        image_inputs=covers if covers else None,
    )

    return HardwareSeed(
        source_type=source_type,
        raw_input=raw,
        inferred_project_name=inferred["inferred_project_name"],
        search_queries=inferred["search_queries"],
        visual_tags=inferred["visual_tags"],
        visual_traits=inferred["visual_traits"],
        core_modules=inferred["core_modules"],
        extracted_title=title,
        author_name=author,
        extracted_description=desc[:800],
        extracted_tags=tags,
        top_comments=comments[:6],
        cover_or_frames=covers,
        direct_oshwhub_urls=direct_urls,
        is_compound_novel=bool(inferred.get("is_compound_novel", False)),
        confidence=float(inferred.get("confidence", 0.75)),
        llm_backend=str(inferred.get("llm_backend", adapter.active_backend)),
    )
