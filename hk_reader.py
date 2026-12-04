import json
import os
import re
import subprocess
import tempfile
import threading
import tkinter as tk
from tkinter import messagebox, scrolledtext, simpledialog
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup

SECTION_URL = "https://www.thestandard.com.hk/hong-kong/"
DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
CONFIG_FILE = os.path.join(
    os.environ.get("APPDATA") or tempfile.gettempdir(),
    "hk_standard_reader_cfg.json",
)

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

_word_cache: dict[str, dict] = {}


def load_saved_api_key() -> str:
    env_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if env_key:
        return env_key
    try:
        if os.path.exists(CONFIG_FILE):
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                return str(data.get("gemini_api_key", "")).strip()
    except Exception:
        pass
    return ""


def save_api_key(api_key: str):
    try:
        os.makedirs(os.path.dirname(CONFIG_FILE), exist_ok=True)
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump({"gemini_api_key": api_key.strip()}, f, ensure_ascii=False, indent=2)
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


def analyze_chunks_with_gemini(body: str, api_key: str, model: str = DEFAULT_GEMINI_MODEL) -> list[dict]:
    """调用 Gemini API 分析文章中适合整体阅读的语块及译文，返回 [{"chunk": "...", "translation": "..."}]"""
    prompt = (
        "你是一位英语阅读教练。请分析下面这篇英文新闻正文，挑出最适合作为“整体阅读语块”"
        "（如固定搭配、介词短语、动宾结构、关键从句/意群）的英文片段，并给出自然准确的中文翻译。\n"
        "要求：\n"
        "1. chunk 必须逐字来自原文，不要改写拼写或标点，长度通常为 2 到 8 个词。\n"
        "2. 只返回合法 JSON 对象，格式严格为："
        '{"chunks":[{"chunk":"原文片段","translation":"中文翻译"}]}\n'
        "3. 不要输出 Markdown 代码块标记或多余说明。\n\n"
        f"正文：\n{body}"
    )

    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
        },
    }

    resp = requests.post(
        endpoint,
        params={"key": api_key},
        json=payload,
        timeout=30,
    )
    resp.raise_for_status()
    data = resp.json()

    candidates = data.get("candidates") or []
    if not candidates:
        raise RuntimeError("Gemini 未返回候选结果")

    parts = ((candidates[0].get("content") or {}).get("parts")) or []
    raw_text = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
    if not raw_text:
        raise RuntimeError("Gemini 返回内容为空")

    cleaned_json = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text, flags=re.I).strip()
    parsed = json.loads(cleaned_json)
    items = parsed.get("chunks") if isinstance(parsed, dict) else parsed
    if not isinstance(items, list):
        raise RuntimeError("Gemini 返回结构不符合预期")

    result = []
    seen = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        ch = str(item.get("chunk", "")).strip()
        tr = str(item.get("translation", "")).strip()
        if ch and tr and ch in body and ch not in seen:
            seen.add(ch)
            result.append({"chunk": ch, "translation": tr})
    return result


def translate_word_zh(word: str) -> str:
    key = word.strip().lower()
    if not key:
        return ""
    if key in _word_cache and _word_cache[key].get("zh"):
        return _word_cache[key]["zh"]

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
                return zh
    except Exception:
        pass

    return "暂无译文"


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

    zh = translate_word_zh(clean_w)
    meaning = zh if not defs else f"{zh}（{'；'.join(defs)}）"

    info = {
        "word": clean_w,
        "phonetic": phonetic or "/暂无音标/",
        "meaning": meaning,
        "zh": zh,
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
        self.root.title("The Standard · Hong Kong 语块分析与单词本")
        self.root.geometry("1160x740")
        self.root.minsize(860, 540)

        self.api_key = load_saved_api_key()
        self.model_name = DEFAULT_GEMINI_MODEL
        self.links: list[str] = []
        self.idx = 0
        self.raw_body = ""
        self.analyzed_chunks: list[dict] = []
        self._bold_spans: list[tuple[str, str, str, str]] = []  # (start, end, chunk, translation)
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

        tk.Button(
            top,
            text="API Key",
            command=self.set_api_key,
            bg="#e2e8f0",
            fg="#0f172a",
            relief=tk.FLAT,
            padx=10,
            pady=5,
            font=("Microsoft YaHei UI", 9),
        ).pack(side=tk.LEFT, padx=(0, 8))

        self.btn_analyze = tk.Button(
            top,
            text="分析",
            command=self.start_analyze_article,
            bg="#1d4ed8",
            fg="#ffffff",
            relief=tk.FLAT,
            padx=14,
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
        self.hover_var = tk.StringVar(value="点击「分析」加粗整体语块后，将鼠标停留在加粗语块上查看翻译")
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

    def set_api_key(self):
        entered = simpledialog.askstring(
            "Gemini API Key",
            "请输入你的 Gemini API Key（将保存在本机配置中）：",
            initialvalue=self.api_key,
            parent=self.root,
        )
        if entered is not None:
            self.api_key = entered.strip()
            save_api_key(self.api_key)
            self.status_var.set("已保存 Gemini API Key" if self.api_key else "已清除 Gemini API Key")

    def render_article_with_bold_chunks(self):
        if not self.raw_body:
            return
        self.text_area.delete("1.0", tk.END)
        self._bold_spans.clear()
        self._last_hover_chunk = ""

        # 在正文全文中找出所有匹配到的整体语块区间（无分隔符，直接加粗）
        spans_to_bold: list[tuple[int, int, str, str]] = []
        occupied = [False] * len(self.raw_body)

        # 按长度降序匹配，优先匹配完整长语块
        sorted_items = sorted(self.analyzed_chunks, key=lambda x: len(x["chunk"]), reverse=True)
        for item in sorted_items:
            ch = item["chunk"]
            tr = item["translation"]
            start_pos = 0
            while True:
                idx = self.raw_body.find(ch, start_pos)
                if idx == -1:
                    break
                end_idx = idx + len(ch)
                if not any(occupied[idx:end_idx]):
                    for k in range(idx, end_idx):
                        occupied[k] = True
                    spans_to_bold.append((idx, end_idx, ch, tr))
                start_pos = end_idx

        spans_to_bold.sort(key=lambda x: x[0])

        cursor = 0
        for s_idx, e_idx, ch, tr in spans_to_bold:
            if s_idx > cursor:
                self.text_area.insert(tk.END, self.raw_body[cursor:s_idx])
            tk_start = self.text_area.index(tk.END + "-1c")
            self.text_area.insert(tk.END, self.raw_body[s_idx:e_idx], "chunk_bold")
            tk_end = self.text_area.index(tk.END + "-1c")
            self._bold_spans.append((tk_start, tk_end, ch, tr))
            cursor = e_idx

        if cursor < len(self.raw_body):
            self.text_area.insert(tk.END, self.raw_body[cursor:])

    def _find_bold_chunk_at(self, tk_idx: str) -> tuple[str, str, str, str] | None:
        for s_i, e_i, ch, tr in self._bold_spans:
            if self.text_area.compare(tk_idx, ">=", s_i) and self.text_area.compare(tk_idx, "<=", e_i):
                return s_i, e_i, ch, tr
        return None

    def _on_mouse_motion(self, event):
        if not self._bold_spans:
            return
        tk_idx = self.text_area.index(f"@{event.x},{event.y}")
        found = self._find_bold_chunk_at(tk_idx)
        self.text_area.tag_remove("chunk_hover", "1.0", tk.END)
        if found:
            s_i, e_i, ch, tr = found
            self.text_area.tag_add("chunk_hover", s_i, e_i)
            if ch != self._last_hover_chunk:
                self._last_hover_chunk = ch
                self.hover_var.set(f"{ch}  →  {tr}")

    def _on_mouse_leave(self, _event):
        self.text_area.tag_remove("chunk_hover", "1.0", tk.END)

    def start_analyze_article(self):
        if self.busy:
            return
        if not self.raw_body.strip():
            messagebox.showinfo("提示", "请先抓取一篇正文后再分析。")
            return
        if not self.api_key:
            self.set_api_key()
            if not self.api_key:
                return

        self._set_busy(True)
        self.status_var.set("正在调用 Gemini 分析整体阅读语块...")

        def worker():
            try:
                chunks = analyze_chunks_with_gemini(self.raw_body, self.api_key, self.model_name)
                self.root.after(0, lambda: self._on_analyze_done(chunks, ""))
            except Exception as exc:
                self.root.after(0, lambda: self._on_analyze_done([], str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def _on_analyze_done(self, chunks: list[dict], err: str):
        self._set_busy(False)
        if err:
            self.status_var.set("Gemini 分析失败")
            messagebox.showerror("分析失败", f"调用 Gemini 接口出错：\n{err}")
            return

        self.analyzed_chunks = chunks
        self.render_article_with_bold_chunks()
        self.status_var.set(f"分析完成：已加粗 {len(chunks)} 个整体语块，悬停查看翻译")
        if chunks:
            self.hover_var.set("已加粗可整体阅读的语块，将鼠标停留在加粗语块上显示翻译")
        else:
            self.hover_var.set("未识别出可加粗语块，可再次点击「分析」")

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
                    msg = f"第 {self.idx + 1} / {len(self.links)} 篇 · 点击「分析」识别语块，双击单词加入右侧单词本"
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
            self.analyzed_chunks = []
            self._bold_spans.clear()
            self._last_hover_chunk = ""
            self.text_area.delete("1.0", tk.END)
            self.text_area.insert(tk.END, self.raw_body)
            self.hover_var.set("正文已加载，点击顶部「分析」让 Gemini 标出整体阅读语块")
        else:
            messagebox.showinfo("提示", msg)
        self._set_busy(False)


def main():
    root = tk.Tk()
    ReaderGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
