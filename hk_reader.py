import json
import re
import threading
import tkinter as tk
from tkinter import messagebox, scrolledtext
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup

SECTION_URL = "https://www.thestandard.com.hk/section-news-list/section/hong-kong/"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-HK,en;q=0.9",
}

NOISE_PATTERNS = [
    r"^(Home|News|Hong Kong|China|World|Business|Lifestyle|Sport|Editorial|Video)$",
    r"Copyright\s*©",
    r"All rights reserved",
    r"Sing Tao",
    r"Follow us on",
    r"Subscribe",
    r"Advertisement",
    r"Read more",
]

CHUNK_TRIGGERS = {
    "in", "on", "at", "to", "for", "with", "by", "from", "of",
    "and", "but", "or", "so", "because", "when", "while", "which",
    "that", "who", "whom", "whose", "as", "rather", "without", "through",
    "into", "onto", "after", "before", "since", "although", "though",
}

_chunk_cache: dict[str, str] = {}
_word_cache: dict[str, dict] = {}


def clean_line(text: str) -> str:
    text = re.sub(r"https?://\S+|www\.\S+", "", text)
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    return text.strip()


def is_valid_paragraph(line: str) -> bool:
    if len(line) < 30:
        return False
    if re.search(r"\.(com|hk|org|net)/", line, re.I):
        return False
    return not any(re.search(pat, line, re.I) for pat in NOISE_PATTERNS)


def get_hk_links() -> list[str]:
    resp = requests.get(SECTION_URL, headers=HEADERS, timeout=12)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    links = []
    seen = set()
    for a in soup.find_all("a", href=True):
        raw_href = a["href"].strip()
        if not raw_href or raw_href.startswith(("#", "javascript:", "mailto:")):
            continue
        full_url = urljoin(SECTION_URL, raw_href)
        if "thestandard.com.hk" not in full_url:
            continue
        if not re.search(r"/(section-news-list|hong-kong|china|world|business|lifestyle|sport|opinion|video)/?$", full_url, re.I):
            if re.search(r"\.(jpg|jpeg|png|gif|webp|pdf|css|js|xml)$", full_url, re.I):
                continue
            path = full_url.split("thestandard.com.hk", 1)[-1]
            if re.search(r"/\d+", path) or path.count("/") >= 3:
                if full_url not in seen:
                    seen.add(full_url)
                    links.append(full_url)
    return links[:20]


def fetch_pure_body(url: str) -> str:
    resp = requests.get(url, headers=HEADERS, timeout=12)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    for tag in soup(["script", "style", "nav", "header", "footer", "aside", "figure", "figcaption"]):
        tag.decompose()

    container = (
        soup.select_one(".article-content")
        or soup.select_one(".news-content")
        or soup.select_one(".story-body")
        or soup.select_one("article")
        or soup.body
    )

    paragraphs = []
    if container:
        for p in container.find_all("p"):
            cleaned = clean_line(p.get_text(" ", strip=True))
            if is_valid_paragraph(cleaned) and cleaned not in paragraphs:
                paragraphs.append(cleaned)

    return "\n\n".join(paragraphs)


def split_paragraph_chunks(paragraph: str) -> list[str]:
    words = paragraph.strip().split()
    chunks = []
    cur = []

    for i, w in enumerate(words):
        low = re.sub(r"[^a-zA-Z-]", "", w).lower()
        if i > 0 and len(cur) >= 2 and low in CHUNK_TRIGGERS:
            chunks.append(" ".join(cur))
            cur = [w]
        else:
            cur.append(w)

        if re.search(r"[,.;:!?—]$", w) and cur:
            chunks.append(" ".join(cur))
            cur = []

    if cur:
        chunks.append(" ".join(cur))
    return chunks


def translate_chunk_text(text: str) -> str:
    """多源翻译语块（Google gtx -> MyMemory），带缓存与超时兜底"""
    key = re.sub(r"\s+", " ", text.replace("|", " ")).strip()
    if not key:
        return ""
    if key in _chunk_cache:
        return _chunk_cache[key]

    # 1. Google 翻译接口
    try:
        resp = requests.get(
            "https://translate.googleapis.com/translate_a/single",
            params={"client": "gtx", "sl": "en", "tl": "zh-CN", "dt": "t", "q": key},
            timeout=5,
        )
        if resp.ok:
            data = json.loads(resp.text)
            zh = "".join(item[0] for item in data[0] if item and item[0]).strip()
            if zh:
                _chunk_cache[key] = zh
                return zh
    except Exception:
        pass

    # 2. 备用翻译接口（MyMemory）
    try:
        resp = requests.get(
            "https://api.mymemory.translated.net/get",
            params={"q": key, "langpair": "en|zh-CN"},
            timeout=6,
        )
        if resp.ok:
            data = resp.json()
            zh = (data.get("responseData") or {}).get("translatedText", "").strip()
            if zh and "MYMEMORY WARNING" not in zh.upper():
                _chunk_cache[key] = zh
                return zh
    except Exception:
        pass

    return "当前网络无法获取译文（请检查网络连接或稍后再试）"


def lookup_word_info(word: str) -> dict:
    """查询单词音标、中文释义与发音链接"""
    clean_w = re.sub(r"^[^a-zA-Z-]+|[^a-zA-Z-]+$", "", word).lower()
    if not clean_w:
        return {"word": word, "phonetic": "", "meaning": "", "audio_url": ""}
    if clean_w in _word_cache:
        return _word_cache[clean_w]

    phonetic = ""
    audio_url = ""
    en_defs = []

    try:
        resp = requests.get(
            f"https://api.dictionaryapi.dev/api/v2/entries/en/{clean_w}",
            timeout=5,
        )
        if resp.ok:
            entries = resp.json()
            if isinstance(entries, list) and entries:
                entry = entries[0]
                phonetic = entry.get("phonetic") or ""
                for p_item in entry.get("phonetics") or []:
                    if not phonetic and p_item.get("text"):
                        phonetic = p_item["text"]
                    if not audio_url and p_item.get("audio"):
                        audio_url = p_item["audio"]
                for m_item in entry.get("meanings") or []:
                    part = m_item.get("partOfSpeech", "")
                    for d_item in (m_item.get("definitions") or [])[:2]:
                        defn = d_item.get("definition", "").strip()
                        if defn:
                            en_defs.append(f"[{part}] {defn}" if part else defn)
                        if len(en_defs) >= 3:
                            break
                    if len(en_defs) >= 3:
                        break
    except Exception:
        pass

    zh_meaning = translate_chunk_text(clean_w)
    combined = f"中文：{zh_meaning}"
    if en_defs:
        combined += "  |  英释：" + "；".join(en_defs[:2])

    info = {
        "word": clean_w,
        "phonetic": phonetic or "/无音标/",
        "meaning": combined,
        "audio_url": audio_url,
    }
    _word_cache[clean_w] = info
    return info


class ReaderGUI:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("The Standard · Hong Kong 语块与单词训练器")
        self.root.geometry("960x720")
        self.root.minsize(760, 540)

        self.links: list[str] = []
        self.idx = 0
        self.raw_body = ""
        self.busy = False
        self._hover_timer = None
        self._last_hover_chunk = ""
        self._chunk_spans: list[tuple[str, str, str]] = []  # (start_idx, end_idx, chunk_text)

        self._build_ui()
        self.start_load_article(is_next=False)

    def _build_ui(self):
        top = tk.Frame(self.root, padx=12, pady=10, bg="#f8fafc")
        top.pack(fill=tk.X)

        self.status_var = tk.StringVar(value="正在准备抓取 Hong Kong 栏目...")
        tk.Label(
            top,
            textvariable=self.status_var,
            anchor="w",
            bg="#f8fafc",
            fg="#334155",
            font=("Microsoft YaHei UI", 10),
        ).pack(side=tk.LEFT, fill=tk.X, expand=True)

        self.sep_var = tk.BooleanVar(value=True)
        tk.Checkbutton(
            top,
            text="显示语块分隔符 (|)",
            variable=self.sep_var,
            command=self.refresh_display,
            bg="#f8fafc",
            font=("Microsoft YaHei UI", 9),
        ).pack(side=tk.LEFT, padx=(0, 10))

        self.btn_next = tk.Button(
            top,
            text="抓取下一篇 →",
            command=lambda: self.start_load_article(is_next=True),
            bg="#991b1b",
            fg="#ffffff",
            relief=tk.FLAT,
            padx=14,
            pady=5,
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        self.btn_next.pack(side=tk.LEFT)

        # 语块悬停翻译提示条
        hover_bar = tk.Frame(self.root, padx=12, pady=6, bg="#eff6ff")
        hover_bar.pack(fill=tk.X, padx=12, pady=(0, 6))
        self.hover_var = tk.StringVar(value="语块翻译：将鼠标停留在任意语块上自动显示译文")
        tk.Label(
            hover_bar,
            textvariable=self.hover_var,
            anchor="w",
            justify=tk.LEFT,
            wraplength=900,
            bg="#eff6ff",
            fg="#1e3a8a",
            font=("Microsoft YaHei UI", 10),
        ).pack(fill=tk.X)

        # 正文与语块显示区
        self.text_area = scrolledtext.ScrolledText(
            self.root,
            wrap=tk.WORD,
            font=("Segoe UI", 12),
            padx=16,
            pady=14,
            spacing1=4,
            spacing2=6,
            spacing3=6,
            bg="#ffffff",
            fg="#0f172a",
            relief=tk.FLAT,
            highlightthickness=1,
            highlightbackground="#e2e8f0",
        )
        self.text_area.pack(fill=tk.BOTH, expand=True, padx=12, pady=(0, 8))
        self.text_area.tag_configure("word_hi", background="#fde047", foreground="#0f172a")
        self.text_area.tag_configure("chunk_
