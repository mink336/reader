import json
import re
import threading
import tkinter as tk
from tkinter import messagebox, scrolledtext
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup

SECTION_URL = "https://www.thestandard.com.hk/hong-kong/"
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
    clean_w = re.sub(r"^[^a-zA-Z-]+|[^a-zA-Z-]+$", "", word).lower()
    if not clean_w:
        return {"word": word, "phonetic": "", "meaning": "未识别到有效英文单词", "audio_url": ""}
    if clean_w in _word_cache:
        return _word_cache[clean_w]

    phonetic = ""
    audio_url = ""
    en_defs = []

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
                    for d_item in (m_item.get("definitions") or [])[:2]:
                        defn = d_item.get("definition", "").strip()
                        if defn:
                            en_defs.append(f"[{part}] {defn}" if part else defn)
                        if len(en_defs) >= 2:
                            break
                    if len(en_defs) >= 2:
                        break
    except Exception:
        pass

    zh_meaning = translate_chunk_text(clean_w)
    parts = [f"中文：{zh_meaning}"]
    if en_defs:
        parts.append("英释：" + "；".join(en_defs))

    info = {
        "word": clean_w,
        "phonetic": phonetic or "/暂无音标/",
        "meaning": "  |  ".join(parts),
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
        self.text_area.tag_configure("chunk_hi", background="#e0f2fe")

        # 双击单词高亮与词义读音区
        word_frame = tk.LabelFrame(
            self.root,
            text=" 双击单词高亮 · 词义与读音 ",
            padx=12,
            pady=8,
            bg="#f8fafc",
            fg="#334155",
            font=("Microsoft YaHei UI", 9),
        )
        word_frame.pack(fill=tk.X, padx=12, pady=(0, 12))

        header_row = tk.Frame(word_frame, bg="#f8fafc")
        header_row.pack(fill=tk.X, pady=(0, 4))

        self.word_title_var = tk.StringVar(value="尚未双击单词")
        tk.Label(
            header_row,
            textvariable=self.word_title_var,
            anchor="w",
            bg="#f8fafc",
            fg="#0f172a",
            font=("Microsoft YaHei UI", 10, "bold"),
        ).pack(side=tk.LEFT)

        self.btn_pronounce = tk.Button(
            header_row,
            text="🔊 朗读读音",
            command=self.pronounce_current_word,
            bg="#e2e8f0",
            fg="#0f172a",
            relief=tk.FLAT,
            padx=10,
            pady=2,
            font=("Microsoft YaHei UI", 9),
        )
        self.btn_pronounce.pack(side=tk.RIGHT)

        self.word_detail_var = tk.StringVar(value="双击正文中的任意英文单词，将高亮显示该词并展示音标与释义。")
        tk.Label(
            word_frame,
            textvariable=self.word_detail_var,
            anchor="w",
            justify=tk.LEFT,
            wraplength=900,
            bg="#ffffff",
            fg="#1e293b",
            padx=10,
            pady=8,
            font=("Microsoft YaHei UI", 10),
        ).pack(fill=tk.X)

        self.current_word_info: dict = {}

        # 事件绑定：鼠标移动触发语块悬停翻译、双击单词高亮查词
        self.text_area.bind("<Motion>", self._on_mouse_motion)
        self.text_area.bind("<Leave>", self._on_mouse_leave)
        self.text_area.bind("<Double-Button-1>", self._on_word_double_click)

    def _set_busy(self, busy: bool):
        self.busy = busy
        self.btn_next.config(state=tk.DISABLED if busy else tk.NORMAL)

    def refresh_display(self):
        if not self.raw_body:
            return
        self.text_area.delete("1.0", tk.END)
        self._chunk_spans.clear()
        self._last_hover_chunk = ""

        paras = [p.strip() for p in self.raw_body.split("\n\n") if p.strip()]
        sep = " | " if self.sep_var.get() else "  "

        for p_i, para in enumerate(paras):
            chunks = split_paragraph_chunks(para)
            for c_i, ch in enumerate(chunks):
                start_idx = self.text_area.index(tk.END + "-1c")
                self.text_area.insert(tk.END, ch)
                end_idx = self.text_area.index(tk.END + "-1c")
                self._chunk_spans.append((start_idx, end_idx, ch))
                if c_i < len(chunks) - 1:
                    self.text_area.insert(tk.END, sep)
            if p_i < len(paras) - 1:
                self.text_area.insert(tk.END, "\n\n")

    def _find_chunk_at_index(self, tk_idx: str) -> tuple[str, str, str] | None:
        for start_i, end_i, ch in self._chunk_spans:
            if self.text_area.compare(tk_idx, ">=", start_i) and self.text_area.compare(tk_idx, "<=", end_i):
                return start_i, end_i, ch
        return None

    def _on_mouse_motion(self, event):
        if self._hover_timer:
            self.root.after_cancel(self._hover_timer)
        self._hover_timer = self.root.after(350, lambda: self._trigger_hover_translate(event.x, event.y))

    def _on_mouse_leave(self, _event):
        if self._hover_timer:
            self.root.after_cancel(self._hover_timer)
            self._hover_timer = None
        self.text_area.tag_remove("chunk_hi", "1.0", tk.END)

    def _trigger_hover_translate(self, x: int, y: int):
        if not self.raw_body:
            return
        tk_idx = self.text_area.index(f"@{x},{y}")
        found = self._find_chunk_at_index(tk_idx)
        self.text_area.tag_remove("chunk_hi", "1.0", tk.END)
        if not found:
            return
        start_i, end_i, chunk_txt = found
        self.text_area.tag_add("chunk_hi", start_i, end_i)

        if chunk_txt == self._last_hover_chunk:
            return
        self._last_hover_chunk = chunk_txt
        self.hover_var.set(f"语块：{chunk_txt}\n译文：正在翻译...")

        def worker():
            zh = translate_chunk_text(chunk_txt)
            self.root.after(0, lambda: self._apply_hover_result(chunk_txt, zh))

        threading.Thread(target=worker, daemon=True).start()

    def _apply_hover_result(self, chunk_txt: str, zh: str):
        if chunk_txt == self._last_hover_chunk:
            self.hover_var.set(f"语块：{chunk_txt}\n译文：{zh}")
            
    def _on_word_double_click(self, event):
        tk_idx = self.text_area.index(f"@{event.x},{event.y}")
        line_num, col_str = tk_idx.split(".")
        col = int(col_str)
        line_text = self.text_area.get(f"{line_num}.0", f"{line_num}.end")

        target_word = ""
        start_col = None
        end_col = None
        for m in re.finditer(r"[A-Za-z]+(?:-[A-Za-z]+)*", line_text):
            if m.start() <= col <= m.end():
                target_word = m.group(0)
                start_col, end_col = m.start(), m.end()
                break

        if not target_word:
            self.word_title_var.set("未选中英文单词")
            self.word_detail_var.set("请双击英文字母位置（避开分隔符 | 或纯标点）。")
            return

        self.text_area.tag_remove("word_hi", "1.0", tk.END)
        self.text_area.tag_add("word_hi", f"{line_num}.{start_col}", f"{line_num}.{end_col}")

        self.word_title_var.set(f"{target_word}  （查询中...）")
        self.word_detail_var.set("正在获取音标与词义...")

        def worker():
            info = lookup_word_info(target_word)
            self.root.after(0, lambda: self._show_word_info(info))

        threading.Thread(target=worker, daemon=True).start()

    def _show_word_info(self, info: dict):
        self.current_word_info = info
        w = info.get("word", "")
        ph = info.get("phonetic", "")
        self.word_title_var.set(f"{w}    {ph}")
        self.word_detail_var.set(info.get("meaning", ""))
   

    def pronounce_current_word(self):
        w = self.current_word_info.get("word")
        if not w:
            return

        def worker():
            # 优先使用 Windows PowerShell 系统语音朗读
            try:
                import subprocess
                ps_cmd = (
                    f"Add-Type -AssemblyName System.Speech; "
                    f"$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                    f"$s.Speak('{w}')"
                )
                subprocess.run(
                    ["powershell", "-NoProfile", "-Command", ps_cmd],
                    timeout=8,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                return
            except Exception:
                pass

            # 备选：下载音频流并用系统播放器/内存缓冲播放
            audio_url = self.current_word_info.get("audio_url") or (
                f"https://dict.youdao.com/dictvoice?audio={w}&type=2"
            )
            try:
                r = requests.get(audio_url, timeout=5)
                if r.ok and r.content:
                    import tempfile, os
                    tmp_path = os.path.join(tempfile.gettempdir(), f"hk_word_{w}.mp3")
                    with open(tmp_path, "wb") as f:
                        f.write(r.content)
                    os.startfile(tmp_path)
            except Exception:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def start_load_article(self, is_next: bool):
        if self.busy:
            return
        self._set_busy(True)
        self.status_var.set("正在抓取下一篇纯正文..." if is_next else "正在获取 Hong Kong 栏目文章...")

        def worker():
            try:
                if not self.links:
                    self.links = get_hk_links()
                    self.idx = 0
                elif is_next:
                    self.idx = (self.idx + 1) % len(self.links)

                if not self.links:
                    self.root.after(0, lambda: self._on_load_done("", "未找到可用文章链接"))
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
                    msg = f"第 {self.idx + 1} / {len(self.links)} 篇 · 鼠标悬停语块译文 · 双击单词查词义读音"
                else:
                    msg = "未能提取到有效正文，请稍后再试"
                self.root.after(0, lambda: self._on_load_done(body, msg))
            except Exception as exc:
                self.root.after(0, lambda: self._on_load_done("", f"抓取失败：{exc}"))

        threading.Thread(target=worker, daemon=True).start()

    def _on_load_done(self, body: str, msg: str):
        self.status_var.set(msg)
        if body:
            self.raw_body = body
            self.refresh_display()
            self.hover_var.set("语块翻译：将鼠标停留在任意语块上自动显示译文")
            self.word_title_var.set("尚未双击单词")
            self.word_detail_var.set("双击正文中的任意英文单词，将高亮显示该词并展示音标与释义。")
        else:
            messagebox.showinfo("提示", msg)
        self._set_busy(False)


def main():
    root = tk.Tk()
    ReaderGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
