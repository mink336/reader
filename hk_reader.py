import re
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup

SECTION_URL = "https://www.thestandard.com.hk/section-news-list/section/hong-kong/"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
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

# 常见语块切分触发词（介词、连词、关系词等）
CHUNK_TRIGGERS = {
    "in", "on", "at", "to", "for", "with", "by", "from", "of",
    "and", "but", "or", "so", "because", "when", "while", "which",
    "that", "who", "whom", "whose", "as", "rather", "without", "through",
    "into", "onto", "after", "before", "since", "although", "though"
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


def split_into_chunks(paragraph: str) -> list[str]:
    """将单段英文切分为意群语块"""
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


def translate_chunk(chunk: str) -> str:
    """翻译单个语块（带缓存与兜底）"""
    key = chunk.strip()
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
            data = resp.json()
            zh = "".join(item[0] for item in data[0] if item and item[0]).strip()
            if zh:
                _trans_cache[key] = zh
                return zh
    except Exception:
        pass

    return "（暂无法翻译，请检查网络）"


def display_chunked_article(body: str):
    """展示语块切分后的全文"""
    paragraphs = [p.strip() for p in body.split("\n\n") if p.strip()]
    all_chunks = []

    print("\n================ 语块切分阅读 ================\n")
    for p_idx, para in enumerate(paragraphs, start=1):
        chunks = split_into_chunks(para)
        print(f"[段落 {p_idx}] " + " | ".join(chunks) + "\n")
        for c in chunks:
            all_chunks.append(c)

    print("==============================================")
    return all_chunks


def interactive_translate_loop(chunks: list[str]):
    """按编号翻译指定语块，或直接回车进入下一篇"""
    while True:
        cmd = input(
            f"\n输入语块编号 (1-{len(chunks)}) 翻译 | [all] 逐段对照翻译 | [Enter] 下一篇 | [q] 退出: "
        ).strip().lower()

        if cmd == "":
            return "next"
        if cmd == "q":
            return "quit"
        if cmd == "all":
            print("\n--- 逐语块对照翻译 ---")
            for idx, ch in enumerate(chunks, start=1):
                zh = translate_chunk(ch)
                print(f"{idx:02d}. {ch}\n    -> {zh}")
            print("----------------------")
        elif cmd.isdigit():
            num = int(cmd)
            if 1 <= num <= len(chunks):
                ch = chunks[num - 1]
                zh = translate_chunk(ch)
                print(f"\n[{num}] {ch}\n译文：{zh}")
            else:
                print(f"编号超出范围，请输入 1 到 {len(chunks)} 之间的数字。")
        else:
            print("无效指令，请输入数字编号、all、回车或 q。")


def main():
    try:
        links = get_hk_links()
    except Exception as e:
        print(f"获取栏目列表失败：{e}")
        return

    if not links:
        print("未找到可用文章链接。")
        return

    idx = 0
    while idx < len(links):
        url = links[idx]
        print(f"\n--- 正在抓取第 {idx + 1} / {len(links)} 篇 ---")
        try:
            body = fetch_pure_body(url)
        except Exception as e:
            print(f"该篇抓取失败：{e}")
            body = ""

        if not body:
            print("未能提取到有效正文，自动尝试下一篇...")
            idx += 1
            continue

        chunks = display_chunked_article(body)
        action = interactive_translate_loop(chunks)
        if action == "quit":
            break
        idx += 1

    print("已结束。")


if __name__ == "__main__":
    main()
