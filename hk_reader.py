import json
import re
import threading
from urllib.parse import urljoin
import tkinter as tk
from tkinter import messagebox, scrolledtext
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

_trans_cache: dict[str, str] = {}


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
        full_url = urljoin(SECTION_URL, a["href"].strip())
        if "thestandard.com.hk" not in full_url:
            continue
        if not re.search(r"/\d{4,}", full_url):
            continue
        if re.search(r"\.(jpg|jpeg|png|gif|webp|pdf)$", full_url, re.I):
            continue
        if full_url not in seen:
            seen.add(full_url)
            links.append(full_url)
    return links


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


def format_chunked_text(body: str, use_sep: bool = True) -> str:
    paras = [p.strip() for p in body.split("\n\n") if p.strip()]
    sep = " | " if use_sep else "  "
    out = []
    for para in paras:
        out.append(sep.join(split_paragraph_chunks(para)))
    return "\n\n".join(out)


def translate_text(text: str) -> str:
    key = text.strip()
    if not key:
        return ""
    if key in _trans_cache:
        return _trans_cache[key]

    try:
        resp = requests.get(
            "https://translate.googleapis.com/translate_a/single",
            params={"client": "gtx", "sl": "en", "tl": "zh-CN", "dt": "t", "q": key},
            timeout=6,
        )
        if resp.ok:
            data = json.loads(resp.text)
            zh = "".join(item[0] for item in data[0] if item and item[0]).strip()
            if zh:
                _trans_cache[key] = zh
                return zh
    except Exception:
        pass

    return "翻译请求失败或超时，请稍后重试。"


class ReaderGUI:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("The Standard · Hong Kong 阅读与语块训练器")
        self.root.geometry("920x680")
        self.root.minsize(720, 500)

        self.links: list[str] = []
        self.idx = 0
        self.raw_body = ""
        self.busy = False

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
            text="语块分隔符 (|)",
            variable=self.sep_var,
            command=self.refresh_display,
            bg="#f8fafc",
            font=("Microsoft YaHei UI", 9),
        ).pack(side=tk.LEFT, padx=(0, 8))

        self.btn_translate = tk.Button(
            top,
            text="翻译选中语块",
            command=self.translate_selection,
            bg="#0f172a",
            fg="#ffffff",
            relief=tk.FLAT,
            padx=12,
            pady=5,
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        self.btn_translate.pack(side=tk.LEFT, padx=(0, 8))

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

        # 翻译结果区
        trans_frame = tk.LabelFrame(
            self.root,
            text=" 语块译文（选中上方任意语块后点击「翻译选中语块」，或直接双击语块） ",
            padx=12,
            pady=8,
            bg="#f8fafc",
            fg="#475569",
            font=("Microsoft YaHei UI", 9),
        )
        trans_frame.pack(fill=tk.X, padx=12, pady=(0, 12))

        self.trans_box = tk.Text(
            trans_frame,
            height=4,
            wrap=tk.WORD,
            font=("Microsoft YaHei UI", 11),
            bg="#ffffff",
            fg="#1e293b",
            relief=tk.FLAT,
            highlightthickness=1,
            highlightbackground="#cbd5e1",
        )
        self.trans_box.pack(fill=tk.X)

        # 双击文本自动翻译当前语块或选中内容
        self.text_area.bind("<Double-Button-1>", self._on_double_click)

    def _set_busy(self, busy: bool):
        self.busy = busy
        state = tk.DISABLED if busy else tk.NORMAL
        self.btn_next.config(state=state)
        self.btn_translate.config(state=state)

    def refresh_display(self):
        if not self.raw_body:
            return
        formatted = format_chunked_text(self.raw_body, use_sep=self.sep_var.get())
        self.text_area.delete("1.0", tk.END)
        self.text_area.insert(tk.END, formatted)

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
                    msg = f"第 {self.idx + 1} / {len(self.links)} 篇 · 纯正文与语块已就绪"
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
            self.trans_box.delete("1.0", tk.END)
        else:
            messagebox.showinfo("提示", msg)
        self._set_busy(False)

    def _get_target_phrase(self) -> str:
        try:
            selected = self.text_area.get(tk.SEL_FIRST, tk.SEL_LAST).strip()
            if selected:
                return selected.replace("|", " ").strip()
        except tk.TclError:
            pass

        # 未手动拖选时，取光标所在行或附近语块
        cursor_idx = self.text_area.index(tk.INSERT)
        line_num = int(cursor_idx.split(".")[0])
        line_text = self.text_area.get(f"{line_num}.0", f"{line_num}.end").strip()
        if not line_text:
            return ""
        parts = [p.strip() for p in line_text.split("|") if p.strip()]
        if not parts:
            return ""
        col = int(cursor_idx.split(".")[1])
        pos = 0
        for p in parts:
            pos += len(p) + 3
            if col <= pos:
                return p
        return parts[-1]

    def _on_double_click(self, _event):
        self.root.after(30, self.translate_selection)

    def translate_selection(self):
        if self.busy:
            return
        phrase = self._get_target_phrase()
        if not phrase:
            return

        self._set_busy(True)
        self.trans_box.delete("1.0", tk.END)
        self.trans_box.insert(tk.END, f"原文：{phrase}\n正在翻译...")

        def worker():
            zh = translate_text(phrase)
            self.root.after(0, lambda: self._show_translation(phrase, zh))

        threading.Thread(target=worker, daemon=True).start()

    def _show_translation(self, phrase: str, zh: str):
        self.trans_box.delete("1.0", tk.END)
        self.trans_box.insert(tk.END, f"原文：{phrase}\n译文：{zh}")
        self._set_busy(False)


def main():
    root = tk.Tk()
    ReaderGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
