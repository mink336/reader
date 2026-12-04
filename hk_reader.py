import json
import os
import re
import subprocess
import tempfile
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

# 高频英语句法/新闻固定短语正则（优先作为整体语块加粗）
PHRASE_PATTERNS = [
    # 1. 高频固定搭配与连词短语
    r"\b(?:in accordance with|in response to|in addition to|in terms of|in favor of|in charge of|on behalf of|as a result of|with regard to|according to|apart from|instead of|rather than|such as|as well as|so far|at least|at most|on average|take place|play a role|make sure|keep in mind|put forward|set up|carry out|step up|roll out|crack down on|come up with|deal with|rely on|lead to|contribute to)\b",
    # 2. 不定式短语 (to + 动词 + 后续词，最多约 7 词，遇标点停)
    r"\bto\s+[a-zA-Z-]{2,}(?:\s+[a-zA-Z0-9'-]{1,}){1,5}",
    # 3. 介词短语 (介词 + 2~6 个词)
    r"\b(?:in|on|at|to|for|with|by|from|of|into|onto|over|under|after|before|between|among|around|near|about|against|across|through|during|despite|without|within)\s+(?:[a-zA-Z0-9'-]+\s+){1,5}[a-zA-Z0-9'-]+\b",
    # 4. 助动词/情态动词/be动词 + 谓语及宾语/表语短语
    r"\b(?:will|would|could|should|can|may|might|must|have|has|had|is|are|was|were|been)\s+(?:not\s+)?(?:[a-zA-Z-]+\s+){1,4}[a-zA-Z0-9'-]+\b",
    # 5. 常见动词 + 名词短语 (2~5 词)
    r"\b(?:announced|launched|introduced|proposed|approved|urged|warned|revealed|confirmed|called|pointed|noted|said|added|told|helped|boosted|cut|raised|backed|faced|built|created|provided|supported|aimed|sought)\s+(?:[a-zA-Z0-9'-]+\s+){1,4}[a-zA-Z0-9'-]+\b",
]


def extract_readable_chunks_local(body: str) -> list[tuple[int, int, str]]:
    """无需 API Key：较充分地识别适合整体阅读的语块区间 (start, end, text)"""
    candidates: list[tuple[int, int, str]] = []

    for pat in PHRASE_PATTERNS:
        for m in re.finditer(pat, body, flags=re.I):
            raw = m.group(0)
            # 若匹配中意外跨过句末标点或分号，截断到标点前
            cut = re.search(r"[.!?;:\n]", raw)
            if cut:
                raw = raw[: cut.start()]
            s = m.start()
            e = s + len(raw)
            phrase = body[s:e].strip()
            # 去掉首尾多余空白后的精确起止位置
            leading_ws = len(raw) - len(raw.lstrip())
            trailing_ws = len(raw) - len(raw.rstrip())
            s += leading_ws
            e -= trailing_ws
            phrase = body[s:e]

            words = phrase.split()
            if 2 <= len(words) <= 8 and len(phrase) >= 6:
                candidates.append((s, e, phrase))

    # 补充专有名词短语（2~5 个词）
    for m in re.finditer(r"\b(?:[A-Z][a-zA-Z'-]*(?:\s+(?:of|for|and|the|in|on|to))?\s+){1,4}[A-Z][a-zA-Z'-]*\b", body):
        s, e = m.start(), m.end()
        phrase = body[s:e].strip()
        if 2 <= len(phrase.split()) <= 6:
            candidates.append((s, e, phrase))

    # 补充一般名词词组（形容词/限定词 + 1~3 个修饰词 + 名词，2~4 词）
    for m in re.finditer(
        r"\b(?:the|a|an|this|that|these|those|their|its|his|her|our|new|more|most|some|many|several|high|low|major|key|local|global|public|private|economic|social|financial)\s+(?:[a-zA-Z-]+\s+){1,2}[a-zA-Z-]{2,}\b",
        body,
        flags=re.I,
    ):
        s, e = m.start(), m.end()
        phrase = body[s:e].strip()
        if 2 <= len(phrase.split()) <= 4:
            candidates.append((s, e, phrase))

    # 按起始位置升序、长度降序排重，避免重叠加粗
    candidates.sort(key=lambda x: (x[0], -(x[1] - x[0])))
    selected: list[tuple[int, int, str]] = []
    last_end = -1
    for s, e, phrase in candidates:
        if s >= last_end:
            selected.append((s, e, phrase))
            last_end = e

    return selected

_chunk_trans_cache: dict[str, str] = {}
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
        if re.search(
            r"/(section-news-list|hong-kong|china|world|business|lifestyle|sport|opinion|video)/?$",
            full_url,
            re.I,
        ):
            continue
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
        self.root.geometry("1160x740")
        self.root.minsize(860, 540)

        self.links: list[str] = []
        self.idx = 0
        self.raw_body = ""
        self._bold_spans: list[tuple[str, str, str]] = []  # (tk_start, tk_end, chunk_text)
        self._hover_timer = None
        self._last_hover_chunk = ""
        self.busy = False

        self.vocab_items: list[dict] = []
        self._vocab_set: set[str] = set()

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

        self.btn_analyze = tk.Button(
            top,
            text="分析",
            command=self.analyze_article_local,
            bg="#1d4ed8",
            fg="#ffffff",
            relief=tk.FLAT,
            padx=16,
            pady=5,
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        self.btn_analyze.pack(side=tk.LEFT, padx=(0, 8))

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

        # 悬停加粗语块时显示翻译
        trans_bar = tk.Frame(self.root, padx=12, pady=6, bg="#eff6ff")
        trans_bar.pack(fill=tk.X, padx=12, pady=(0, 6))
        self.hover_var = tk.StringVar(value="点击「分析」加粗整体语块后，将鼠标停留在加粗语块上显示翻译")
        tk.Label(
            trans_bar,
            textvariable=self.hover_var,
            anchor="w",
            justify=tk.LEFT,
            wraplength=1100,
            bg="#eff6ff",
            fg="#1e3a8a",
            font=("Microsoft YaHei UI", 10),
        ).pack(fill=tk.X)

        # 左右分栏：左侧正文，右侧单词本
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

        right_frame = tk.Frame(main_pane, bg="#f8fafc", width=360)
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

        main_pane.add(right_frame, stretch="never", minsize=300)

    def _set_busy(self, busy: bool):
        self.busy = busy
        state = tk.DISABLED if busy else tk.NORMAL
        self.btn_next.config(state=state)
        self.btn_analyze.config(state=state)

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

        self.status_var.set(f"分析完成：已加粗 {len(spans)} 个整体阅读语块，鼠标悬停查看翻译")
        self.hover_var.set("已加粗可整体阅读的语块，将鼠标停留在加粗语块上查看译文")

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
                play_pronunciation(existing["word"], existing.get("audio_url", ""))
            return

        self._vocab_set.add(target_word)
        placeholder = {
            "word": target_word,
            "phonetic": "查询中...",
            "meaning": "正在获取词义...",
            "audio_url": "",
        }
        self.vocab_items.insert(0, placeholder)
        self._render_vocab_list()

        def worker():
            info = lookup_word_info(target_word)
            self.root.after(0, lambda: self._update_vocab_entry(info))

        threading.Thread(target=worker, daemon=True).start()

    def _update_vocab_entry(self, info: dict):
        w = info.get("word", "")
        for item in self.vocab_items:
            if item["word"] == w:
                item.update(info)
                break
        self._render_vocab_list()

    def _render_vocab_list(self):
        for child in self.vocab_list_frame.winfo_children():
            child.destroy()

        self.vocab_title_var.set(f"单词本（{len(self.vocab_items)} 词）")

        for item in self.vocab_items:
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
                wraplength=290,
                bg="#ffffff",
                fg="#334155",
                font=("Microsoft YaHei UI", 9),
            ).pack(fill=tk.X, pady=(4, 0))

    def clear_vocab(self):
        self.vocab_items.clear()
        self._vocab_set.clear()
        self._render_vocab_list()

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
                    msg = f"第 {self.idx + 1} / {len(self.links)} 篇 · 点「分析」加粗语块，双击单词加入右侧单词本"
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
            self._bold_spans.clear()
            self._last_hover_chunk = ""
            self.text_area.delete("1.0", tk.END)
            self.text_area.insert(tk.END, self.raw_body)
            self.hover_var.set("正文已加载，点击顶部「分析」标出整体阅读语块")
        else:
            messagebox.showinfo("提示", msg)
        self._set_busy(False)


def main():
    root = tk.Tk()
    ReaderGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
