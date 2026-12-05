import json
import os
import re
import subprocess
import tempfile
import threading
import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup

SECTION_URL = "https://www.thestandard.com.hk/hong-kong/"

PRESET_URLS = [
    "https://www.thestandard.com.hk/hong-kong/",
    "https://www.thestandard.com.hk/opinion/",
    "https://www.thestandard.com.hk/china/",
    "https://www.thestandard.com.hk/business/",
]

APP_DATA_DIR = os.path.join(
    os.environ.get("APPDATA") or tempfile.gettempdir(),
    "hk_standard_reader",
)
VOCAB_FILE = os.path.join(APP_DATA_DIR, "vocab_book.json")
SETTINGS_FILE = os.path.join(APP_DATA_DIR, "settings.json")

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

FUNCTION_WORDS = {
    # 冠词
    "a", "an", "the",
    # 常见介词
    "in", "on", "at", "to", "for", "with", "by", "from", "of", "into",
    "onto", "over", "under", "above", "below", "after", "before", "since",
    "until", "till", "between", "among", "around", "near", "off", "out",
    "about", "against", "across", "through", "during", "despite", "without",
    "within", "along", "behind", "beyond", "toward", "towards", "per",
    # 常见连词
    "and", "but", "or", "nor", "so", "yet", "because", "when",
    "while", "where", "which", "that", "who", "whom", "whose", "if",
    "unless", "although", "though", "even", "as", "than", "whether",
    # 助动词 / 情态动词 / be 动词常见形式
    "is", "am", "are", "was", "were", "be", "been", "being",
    "have", "has", "had", "having",
    "do", "does", "did", "doing", "done",
    "will", "would", "shall", "should", "can", "could", "may", "might", "must",
    # 代词 / 限定词
    "i", "me", "my", "mine", "we", "us", "our", "ours",
    "you", "your", "yours", "he", "him", "his", "she", "her", "hers",
    "it", "its", "they", "them", "their", "theirs",
    "this", "these", "those", "some", "any", "no", "none", "each",
    "every", "either", "neither", "both", "all", "few", "little", "much", "many",
    "one", "ones", "other", "others", "another", "such",
    # 常见虚化副词 / 标记词
    "not", "very", "too", "also", "just", "only", "now", "then",
    "here", "there", "up", "down", "back", "away", "again", "already",
    "still", "ever", "never",
}

_chunk_trans_cache: dict[str, str] = {}
_word_cache: dict[str, dict] = {}


def load_url_settings() -> dict:
    default_cfg = {
        "last_url": SECTION_URL,
        "recent_urls": list(PRESET_URLS),
    }
    try:
        if not os.path.exists(SETTINGS_FILE):
            return default_cfg
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return default_cfg

        last_url = str(data.get("last_url") or SECTION_URL).strip()
        if "section-news-list/section/" in last_url:
            last_url = SECTION_URL

        raw_list = data.get("recent_urls")
        merged: list[str] = []

        if isinstance(raw_list, list):
            for u in raw_list:
                s = str(u).strip()
                if s and "section-news-list/section/" not in s and s not in merged:
                    merged.append(s)

        for u in PRESET_URLS:
            if u not in merged:
                merged.append(u)

        if last_url and last_url not in merged:
            merged.insert(0, last_url)

        return {
            "last_url": last_url or SECTION_URL,
            "recent_urls": merged[:20],
        }
    except Exception:
        return default_cfg


def save_url_settings(last_url: str, recent_urls: list[str]):
    try:
        os.makedirs(APP_DATA_DIR, exist_ok=True)
        clean_recent = []
        if last_url and last_url.strip():
            clean_recent.append(last_url.strip())
        for u in recent_urls:
            s = str(u).strip()
            if s and s not in clean_recent:
                clean_recent.append(s)
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "last_url": last_url.strip() or SECTION_URL,
                    "recent_urls": clean_recent[:20],
                },
                f,
                ensure_ascii=False,
                indent=2,
            )
    except Exception:
        pass


def load_vocab_from_disk() -> list[dict]:
    try:
        if not os.path.exists(VOCAB_FILE):
            return []
        with open(VOCAB_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, list):
            return []
        cleaned = []
        seen = set()
        for row in data:
            if not isinstance(row, dict):
                continue
            w = str(row.get("word", "")).strip().lower()
            if not w or w in seen:
                continue
            seen.add(w)
            cleaned.append({
                "word": w,
                "phonetic": str(row.get("phonetic", "/暂无音标/")),
                "meaning": str(row.get("meaning", "")),
                "audio_url": str(row.get("audio_url", "")),
                "hits": max(1, int(row.get("hits", 1))),
            })
        return cleaned
    except Exception:
        return []


def save_vocab_to_disk(items: list[dict]):
    try:
        os.makedirs(APP_DATA_DIR, exist_ok=True)
        with open(VOCAB_FILE, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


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


def get_hk_links(base_url: str = SECTION_URL) -> list[str]:
    resp = requests.get(base_url, headers=HEADERS, timeout=12)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    base_clean = base_url.rstrip("/").lower()
    links = []
    seen = set()
    for a in soup.find_all("a", href=True):
        raw_href = a["href"].strip()
        if not raw_href or raw_href.startswith(("#", "javascript:", "mailto:")):
            continue
        full_url = urljoin(base_url, raw_href).split("#", 1)[0].strip()
        if "thestandard.com.hk" not in full_url:
            continue
        if full_url.rstrip("/").lower() == base_clean:
            continue
        if re.search(r"\.(jpg|jpeg|png|gif|webp|pdf|css|js|xml|svg|ico)$", full_url, re.I):
            continue
        if re.search(r"/(privacy|terms|contact|about|subscribe|advertise|login|search)(/|$)", full_url, re.I):
            continue

        path = full_url.split("thestandard.com.hk", 1)[-1].strip("/")
        segments = [seg for seg in path.split("/") if seg]
        if re.search(r"\d{4,}|-\d+", path) or len(segments) >= 2:
            if full_url not in seen:
                seen.add(full_url)
                links.append(full_url)
    return links[:40]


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


def is_function_word(token: str) -> bool:
    clean = re.sub(r"^[^a-zA-Z']+|[^a-zA-Z']+$", "", token).lower()
    if not clean:
        return True
    return clean in FUNCTION_WORDS


def extract_readable_chunks_local(body: str) -> list[tuple[int, int, str]]:
    """
    识别需要加粗的区间（非虚词连续片段），返回 [(start, end, text), ...]。
    虚词保持不加粗，其余词加粗。
    """
    spans: list[tuple[int, int, str]] = []
    for m in re.finditer(r"[A-Za-z0-9']+(?:-[A-Za-z0-9']+)*", body):
        word = m.group(0)
        if is_function_word(word):
            continue
        s, e = m.start(), m.end()
        if spans and body[spans[-1][1] : s].strip(" -") == "" and "\n" not in body[spans[-1][1] : s]:
            prev_s, _, _ = spans[-1]
            spans[-1] = (prev_s, e, body[prev_s:e])
        else:
            spans.append((s, e, body[s:e]))
    return spans


def translate_text_free(text: str) -> str:
    """免费多源翻译（Google gtx -> MyMemory），带缓存与超时兜底"""
    key = re.sub(r"\s+", " ", text).strip()
    if not key:
        return ""
    if key in _chunk_trans_cache:
        return _chunk_trans_cache[key]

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
                _chunk_trans_cache[key] = zh
                return zh
    except Exception:
        pass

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
                _chunk_trans_cache[key] = zh
                return zh
    except Exception:
        pass

    return "暂无译文（网络超时或接口受限）"


def lookup_word_info(word: str) -> dict:
    clean_w = re.sub(r"^[^a-zA-Z-]+|[^a-zA-Z-]+$", "", word).lower()
    if not clean_w:
        return {"word": word, "phonetic": "", "meaning": "", "audio_url": ""}
    if clean_w in _word_cache:
        return _word_cache[clean_w]

    phonetic = ""
    audio_url = ""
    defs = []

    try:
        resp = requests.get(
            f"https://api.dictionaryapi.dev/api/v2/entries/en/{clean_w}",
            timeout=4,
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
                    for d_item in (m_item.get("definitions") or [])[:1]:
                        defn = d_item.get("definition", "").strip()
                        if defn:
                            defs.append(f"{part}. {defn}" if part else defn)
                        if len(defs) >= 2:
                            break
                    if len(defs) >= 2:
                        break
    except Exception:
        pass

    zh = translate_text_free(clean_w)
    meaning = zh if not defs else f"{zh}（{'；'.join(defs)}）"

    info = {
        "word": clean_w,
        "phonetic": phonetic or "/暂无音标/",
        "meaning": meaning,
        "audio_url": audio_url,
    }
    _word_cache[clean_w] = info
    return info


def play_pronunciation(word: str, audio_url: str = ""):
    if not word:
        return

    def worker():
        try:
            ps_cmd = (
                f"Add-Type -AssemblyName System.Speech; "
                f"$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                f"$s.Speak('{word}')"
            )
            subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                timeout=8,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return
        except Exception:
            pass

        url = audio_url or f"https://dict.youdao.com/dictvoice?audio={word}&type=2"
        try:
            r = requests.get(url, timeout=5)
            if r.ok and r.content:
                tmp_path = os.path.join(tempfile.gettempdir(), f"hk_word_{word}.mp3")
                with open(tmp_path, "wb") as f:
                    f.write(r.content)
                os.startfile(tmp_path)
        except Exception:
            pass

    threading.Thread(target=worker, daemon=True).start()


class ReaderGUI:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("The Standard · Hong Kong 语块阅读与单词本")
        self.root.geometry("1180x740")
        self.root.minsize(880, 540)

        url_cfg = load_url_settings()
        self.last_url: str = url_cfg["last_url"]
        self.recent_urls: list[str] = url_cfg["recent_urls"]

        self.links: list[str] = []
        self.idx = 0
        self.raw_body = ""
        self._bold_spans: list[tuple[str, str, str]] = []
        self._hover_timer = None
        self._last_hover_chunk = ""
        self.busy = False

        self.vocab_items: list[dict] = load_vocab_from_disk()
        self._vocab_set: set[str] = {x["word"] for x in self.vocab_items}

        self._build_ui()
        self._render_vocab_list()
        self.start_load_article(is_next=False)

    def _build_ui(self):
        top = tk.Frame(self.root, padx=12, pady=10, bg="#f8fafc")
        top.pack(fill=tk.X)

        url_row = tk.Frame(top, bg="#f8fafc")
        url_row.pack(fill=tk.X, pady=(0, 6))

        tk.Label(
            url_row,
            text="网址：",
            bg="#f8fafc",
            fg="#334155",
            font=("Microsoft YaHei UI", 10, "bold"),
        ).pack(side=tk.LEFT)

        self.url_var = tk.StringVar(value=self.last_url)
        self.url_combo = ttk.Combobox(
            url_row,
            textvariable=self.url_var,
            values=self.recent_urls,
            font=("Segoe UI", 10),
        )
        self.url_combo.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8), ipady=2)
        self.url_combo.bind("<Return>", lambda _e: self.start_fetch_custom_url())
        self.url_combo.bind("<<ComboboxSelected>>", lambda _e: self.start_fetch_custom_url())

        self.btn_fetch = tk.Button(
            url_row,
            text="抓取",
            command=self.start_fetch_custom_url,
            bg="#0f766e",
            fg="#ffffff",
            relief=tk.FLAT,
            padx=14,
            pady=4,
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        self.btn_fetch.pack(side=tk.LEFT, padx=(0, 8))

        self.btn_analyze = tk.Button(
            url_row,
            text="分析",
            command=self.analyze_article_local,
            bg="#1d4ed8",
            fg="#ffffff",
            relief=tk.FLAT,
            padx=14,
            pady=4,
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        self.btn_analyze.pack(side=tk.LEFT, padx=(0, 8))

        self.btn_next = tk.Button(
            url_row,
            text="抓取下一篇 →",
            command=lambda: self.start_load_article(is_next=True),
            bg="#991b1b",
            fg="#ffffff",
            relief=tk.FLAT,
            padx=14,
            pady=4,
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        self.btn_next.pack(side=tk.LEFT)

        self.status_var = tk.StringVar(value="正在准备抓取文章...")
        tk.Label(
            top,
            textvariable=self.status_var,
            anchor="w",
            bg="#f8fafc",
            fg="#334155",
            font=("Microsoft YaHei UI", 9),
        ).pack(fill=tk.X)

        trans_bar = tk.Frame(self.root, padx=12, pady=6, bg="#eff6ff")
        trans_bar.pack(fill=tk.X, padx=12, pady=(0, 6))
        self.hover_var = tk.StringVar(value="点击「分析」后虚词保持不加粗、其余加粗，鼠标停留在加粗语块上查看该语块翻译")
        tk.Label(
            trans_bar,
            textvariable=self.hover_var,
            anchor="w",
            justify=tk.LEFT,
            wraplength=1120,
            bg="#eff6ff",
            fg="#1e3a8a",
            font=("Microsoft YaHei UI", 10),
        ).pack(fill=tk.X)

        main_pane = tk.PanedWindow(self.root, orient=tk.HORIZONTAL, sashwidth=6, bg="#e2e8f0")
        main_pane.pack(fill=tk.BOTH, expand=True, padx=12, pady=(0, 12))

        left_frame = tk.Frame(main_pane, bg="#ffffff")
        self.text_area = scrolledtext.ScrolledText(
            left_frame,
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
        )
        self.text_area.pack(fill=tk.BOTH, expand=True)
        self.text_area.tag_configure("chunk_bold", font=("Segoe UI", 12, "bold"), foreground="#0f172a")
        self.text_area.tag_configure("chunk_hover", background="#dbeafe")

        self.text_area.bind("<Motion>", self._on_mouse_motion)
        self.text_area.bind("<Leave>", self._on_mouse_leave)
        self.text_area.bind("<Double-Button-1>", self._on_word_double_click)
        main_pane.add(left_frame, stretch="always", minsize=480)

        right_frame = tk.Frame(main_pane, bg="#f8fafc", width=380)
        right_header = tk.Frame(right_frame, bg="#f8fafc", padx=10, pady=8)
        right_header.pack(fill=tk.X)

        self.vocab_title_var = tk.StringVar(value="单词本（双击正文单词加入）")
        tk.Label(
            right_header,
            textvariable=self.vocab_title_var,
            anchor="w",
            bg="#f8fafc",
            fg="#0f172a",
            font=("Microsoft YaHei UI", 10, "bold"),
        ).pack(side=tk.LEFT, fill=tk.X, expand=True)

        tk.Button(
            right_header,
            text="按次数排序",
            command=self.sort_vocab_by_count,
            bg="#dbeafe",
            fg="#1e40af",
            relief=tk.FLAT,
            padx=8,
            pady=2,
            font=("Microsoft YaHei UI", 8, "bold"),
        ).pack(side=tk.RIGHT, padx=(0, 6))

        tk.Button(
            right_header,
            text="清空",
            command=self.clear_vocab,
            bg="#e2e8f0",
            fg="#334155",
            relief=tk.FLAT,
            padx=8,
            pady=2,
            font=("Microsoft YaHei UI", 8),
        ).pack(side=tk.RIGHT)

        canvas_wrap = tk.Frame(right_frame, bg="#f8fafc")
        canvas_wrap.pack(fill=tk.BOTH, expand=True, padx=8, pady=(0, 8))

        self.vocab_canvas = tk.Canvas(canvas_wrap, bg="#f8fafc", highlightthickness=0)
        scrollbar = tk.Scrollbar(canvas_wrap, orient=tk.VERTICAL, command=self.vocab_canvas.yview)
        self.vocab_list_frame = tk.Frame(self.vocab_canvas, bg="#f8fafc")

        self.vocab_list_frame.bind(
            "<Configure>",
            lambda _e: self.vocab_canvas.configure(scrollregion=self.vocab_canvas.bbox("all")),
        )
        self._canvas_win = self.vocab_canvas.create_window((0, 0), window=self.vocab_list_frame, anchor="nw")
        self.vocab_canvas.bind(
            "<Configure>",
            lambda e: self.vocab_canvas.itemconfig(self._canvas_win, width=e.width),
        )
        self.vocab_canvas.configure(yscrollcommand=scrollbar.set)

        self.vocab_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        main_pane.add(right_frame, stretch="never", minsize=320)

    def _set_busy(self, busy: bool):
        self.busy = busy
        state = tk.DISABLED if busy else tk.NORMAL
        self.btn_fetch.config(state=state)
        self.btn_next.config(state=state)
        self.btn_analyze.config(state=state)

    def _remember_url(self, url: str):
        clean_u = url.strip()
        if not clean_u:
            return
        self.last_url = clean_u
        self.recent_urls = [clean_u] + [u for u in self.recent_urls if u != clean_u]
        self.recent_urls = self.recent_urls[:20]
        save_url_settings(self.last_url, self.recent_urls)
        self.url_combo["values"] = self.recent_urls

    def start_fetch_custom_url(self):
        if self.busy:
            return
        raw_url = self.url_var.get().strip()
        if not raw_url:
            messagebox.showinfo("提示", "请先输入网址。")
            return
        if not raw_url.startswith(("http://", "https://")):
            raw_url = "https://" + raw_url
            self.url_var.set(raw_url)

        self._set_busy(True)
        self.status_var.set(f"正在抓取：{raw_url}")

        def worker():
            try:
                is_list_page = bool(
                    re.search(r"/(section-news-list|section|category|tag|archive|sitemap)/?", raw_url, re.I)
                    or raw_url.rstrip("/").lower().endswith(
                        (
                            "thestandard.com.hk",
                            "hong-kong",
                            "opinion",
                            "china",
                            "world",
                            "business",
                            "lifestyle",
                            "sport",
                        )
                    )
                )
                if is_list_page:
                    self.links = get_hk_links(raw_url)
                    self.idx = 0
                    if not self.links:
                        body = fetch_pure_body(raw_url)
                        msg = "已提取当前页面纯正文" if body else "未找到可用文章链接或有效正文"
                        self.root.after(0, lambda: self._on_load_done(body, msg))
                        return

                    body = ""
                    for offset in range(len(self.links)):
                        target_idx = (self.idx + offset) % len(self.links)
                        try:
                            candidate = fetch_pure_body(self.links[target_idx])
                        except Exception:
                            candidate = ""
                        if candidate:
                            self.idx = target_idx
                            body = candidate
                            break
                    msg = (
                        f"第 {self.idx + 1} / {len(self.links)} 篇 · 点「分析」虚词不加粗，双击单词加入右侧单词本"
                        if body
                        else "未能提取到有效正文"
                    )
                    self.root.after(0, lambda: self._on_load_done(body, msg))
                else:
                    self.links = []
                    self.idx = 0
                    body = fetch_pure_body(raw_url)
                    msg = (
                        "单篇网页纯正文已加载 · 点「分析」虚词不加粗，双击单词加入右侧单词本"
                        if body
                        else "未能从该网址提取到有效正文"
                    )
                    self.root.after(0, lambda: self._on_load_done(body, msg))
            except Exception as exc:
                self.root.after(0, lambda: self._on_load_done("", f"抓取失败：{exc}"))

        threading.Thread(target=worker, daemon=True).start()

    def analyze_article_local(self):
        if not self.raw_body.strip():
            messagebox.showinfo("提示", "请先抓取一篇正文后再分析。")
            return

        spans = extract_readable_chunks_local(self.raw_body)
        self.text_area.delete("1.0", tk.END)
        self._bold_spans.clear()
        self._last_hover_chunk = ""

        cursor = 0
        for s_idx, e_idx, phrase in spans:
            if s_idx > cursor:
                self.text_area.insert(tk.END, self.raw_body[cursor:s_idx])
            tk_start = self.text_area.index(tk.END + "-1c")
            self.text_area.insert(tk.END, self.raw_body[s_idx:e_idx], "chunk_bold")
            tk_end = self.text_area.index(tk.END + "-1c")
            self._bold_spans.append((tk_start, tk_end, phrase))
            cursor = e_idx

        if cursor < len(self.raw_body):
            self.text_area.insert(tk.END, self.raw_body[cursor:])

        self.status_var.set(f"分析完成：虚词保持常规，已加粗 {len(spans)} 个加粗块，悬停查看该块翻译")
        self.hover_var.set("虚词不加粗、其余已加粗，鼠标停留在加粗块上仅翻译该加粗块")

    def _find_bold_chunk_at(self, tk_idx: str) -> tuple[str, str, str] | None:
        for s_i, e_i, ch in self._bold_spans:
            if self.text_area.compare(tk_idx, ">=", s_i) and self.text_area.compare(tk_idx, "<=", e_i):
                return s_i, e_i, ch
        return None

    def _on_mouse_motion(self, event):
        if not self._bold_spans:
            return
        if self._hover_timer:
            self.root.after_cancel(self._hover_timer)
        self._hover_timer = self.root.after(280, lambda: self._handle_hover(event.x, event.y))

    def _on_mouse_leave(self, _event):
        if self._hover_timer:
            self.root.after_cancel(self._hover_timer)
            self._hover_timer = None
        self.text_area.tag_remove("chunk_hover", "1.0", tk.END)

    def _handle_hover(self, x: int, y: int):
        tk_idx = self.text_area.index(f"@{x},{y}")
        found = self._find_bold_chunk_at(tk_idx)
        self.text_area.tag_remove("chunk_hover", "1.0", tk.END)
        if not found:
            return

        s_i, e_i, ch = found
        self.text_area.tag_add("chunk_hover", s_i, e_i)

        if ch in _chunk_trans_cache:
            self._last_hover_chunk = ch
            self.hover_var.set(f"{ch}  →  {_chunk_trans_cache[ch]}")
            return

        if ch == self._last_hover_chunk:
            return
        self._last_hover_chunk = ch
        self.hover_var.set(f"{ch}  →  正在翻译...")

        def worker():
            zh = translate_text_free(ch)
            self.root.after(0, lambda: self._apply_hover_translation(ch, zh))

        threading.Thread(target=worker, daemon=True).start()

    def _apply_hover_translation(self, ch: str, zh: str):
        if ch == self._last_hover_chunk:
            self.hover_var.set(f"{ch}  →  {zh}")

    def _on_word_double_click(self, event):
        tk_idx = self.text_area.index(f"@{event.x},{event.y}")
        line_num, col_str = tk_idx.split(".")
        col = int(col_str)
        line_text = self.text_area.get(f"{line_num}.0", f"{line_num}.end")

        target_word = ""
        for m in re.finditer(r"[A-Za-z]+(?:-[A-Za-z]+)*", line_text):
            if m.start() <= col <= m.end():
                target_word = m.group(0).lower()
                break

        if not target_word:
            return

        if target_word in self._vocab_set:
            existing = next((x for x in self.vocab_items if x["word"] == target_word), None)
            if existing:
                existing["hits"] = existing.get("hits", 1) + 1
                self.vocab_items = [existing] + [x for x in self.vocab_items if x["word"] != target_word]
                save_vocab_to_disk(self.vocab_items)
                self._render_vocab_list()
                self.vocab_canvas.yview_moveto(0.0)
                play_pronunciation(existing["word"], existing.get("audio_url", ""))
            return

        self._vocab_set.add(target_word)
        placeholder = {
            "word": target_word,
            "phonetic": "查询中...",
            "meaning": "正在获取词义...",
            "audio_url": "",
            "hits": 1,
        }
        self.vocab_items.insert(0, placeholder)
        save_vocab_to_disk(self.vocab_items)
        self._render_vocab_list()
        self.vocab_canvas.yview_moveto(0.0)

        def worker():
            info = lookup_word_info(target_word)
            self.root.after(0, lambda: self._update_vocab_entry(info))

        threading.Thread(target=worker, daemon=True).start()

    def _update_vocab_entry(self, info: dict):
        w = info.get("word", "")
        for item in self.vocab_items:
            if item["word"] == w:
                hits = item.get("hits", 1)
                item.update(info)
                item["hits"] = hits
                break
        save_vocab_to_disk(self.vocab_items)
        self._render_vocab_list()

    def sort_vocab_by_count(self):
        if len(self.vocab_items) <= 1:
            return
        self.vocab_items.sort(key=lambda x: x.get("hits", 1), reverse=True)
        save_vocab_to_disk(self.vocab_items)
        self._render_vocab_list()
        self.vocab_canvas.yview_moveto(0.0)

    def _render_vocab_list(self):
        for child in self.vocab_list_frame.winfo_children():
            child.destroy()

        self.vocab_title_var.set(f"单词本（{len(self.vocab_items)} 词）")

        for item in self.vocab_items:
            hits = item.get("hits", 1)
            card = tk.Frame(
                self.vocab_list_frame,
                bg="#ffffff",
                padx=10,
                pady=8,
                highlightbackground="#e2e8f0",
                highlightthickness=1,
            )
            card.pack(fill=tk.X, pady=(0, 8))

            top_row = tk.Frame(card, bg="#ffffff")
            top_row.pack(fill=tk.X)

            tk.Label(
                top_row,
                text=item["word"],
                bg="#ffffff",
                fg="#0f172a",
                font=("Segoe UI", 11, "bold"),
            ).pack(side=tk.LEFT)

            tk.Label(
                top_row,
                text=f"  ×{hits}",
                bg="#fef3c7",
                fg="#92400e",
                padx=5,
                pady=1,
                font=("Microsoft YaHei UI", 8, "bold"),
            ).pack(side=tk.LEFT, padx=(6, 0))

            tk.Label(
                top_row,
                text=f"  {item.get('phonetic', '')}",
                bg="#ffffff",
                fg="#64748b",
                font=("Segoe UI", 9),
            ).pack(side=tk.LEFT)

            w_copy = item["word"]
            url_copy = item.get("audio_url", "")
            tk.Button(
                top_row,
                text="🔊 读音",
                command=lambda w=w_copy, u=url_copy: play_pronunciation(w, u),
                bg="#eff6ff",
                fg="#1d4ed8",
                relief=tk.FLAT,
                padx=8,
                pady=2,
                font=("Microsoft YaHei UI", 8, "bold"),
            ).pack(side=tk.RIGHT)

            tk.Label(
                card,
                text=item.get("meaning", ""),
                anchor="w",
                justify=tk.LEFT,
                wraplength=310,
                bg="#ffffff",
                fg="#334155",
                font=("Microsoft YaHei UI", 9),
            ).pack(fill=tk.X, pady=(4, 0))

    def clear_vocab(self):
        self.vocab_items.clear()
        self._vocab_set.clear()
        save_vocab_to_disk(self.vocab_items)
        self._render_vocab_list()

    def start_load_article(self, is_next: bool):
        if self.busy:
            return
        self._set_busy(True)
        self.status_var.set("正在抓取下一篇纯正文..." if is_next else "正在获取文章...")

        def worker():
            try:
                current_section = self.url_var.get().strip() or self.last_url or SECTION_URL
                if not self.links:
                    self.links = get_hk_links(current_section)
                    self.idx = 0
                elif is_next:
                    self.idx = (self.idx + 1) % len(self.links)

                if not self.links:
                    body = fetch_pure_body(current_section)
                    msg = (
                        "单篇网页纯正文已加载 · 点「分析」虚词不加粗，双击单词加入右侧单词本"
                        if body
                        else "未找到可用文章链接或有效正文"
                    )
                    self.root.after(0, lambda: self._on_load_done(body, msg))
                    return

                body = ""
                for offset in range(len(self.links)):
                    target_idx = (self.idx + offset) % len(self.links)
                    try:
                        candidate = fetch_pure_body(self.links[target_idx])
                    except Exception:
                        candidate = ""
                    if candidate:
                        self.idx = target_idx
                        body = candidate
                        break

                if body:
                    msg = f"第 {self.idx + 1} / {len(self.links)} 篇 · 点「分析」虚词不加粗，双击单词加入右侧单词本"
                else:
                    msg = "未能提取到有效正文，请稍后再试"
                self.root.after(0, lambda: self._on_load_done(body, msg))
            except Exception as exc:
                self.root.after(0, lambda: self._on_load_done("", f"抓取失败：{exc}"))

        threading.Thread(target=worker, daemon=True).start()

    def _on_load_done(self, body: str, msg: str):
        self.status_var.set(msg)
        if body:
            current_u = self.url_var.get().strip()
            if current_u:
                self._remember_url(current_u)
            self.raw_body = body
            self._bold_spans.clear()
            self._last_hover_chunk = ""
            self.text_area.delete("1.0", tk.END)
            self.text_area.insert(tk.END, self.raw_body)
            self.hover_var.set("正文已加载，点击顶部「分析」让虚词不加粗、其余加粗")
        else:
            messagebox.showinfo("提示", msg)
        self._set_busy(False)


def main():
    root = tk.Tk()
    ReaderGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
