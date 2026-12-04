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


def clean_line(text: str) -> str:
    # 去除网址、多余空白和标点前空格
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


def main():
    try:
        links = get_hk_links()
    except Exception as e:
        print(f"获取栏目列表失败：{e}")
        return

    if not links:
        print("未找到可用文章链接（可能触发了站点访问校验）。")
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
            print("未能提取到有效正文（可能被拦截），自动尝试下一篇...")
            idx += 1
            continue

        print("\n" + body + "\n")
        cmd = input("[Enter] 抓取下一篇 | [s] 保存为txt | [q] 退出: ").strip().lower()
        if cmd == "q":
            break
        elif cmd == "s":
            filename = f"hk_article_{idx + 1}.txt"
            with open(filename, "w", encoding="utf-8") as f:
                f.write(body)
            print(f"已保存到 {filename}")
            next_cmd = input("继续下一篇？[Enter] 继续 | [q] 退出: ").strip().lower()
            if next_cmd == "q":
                break

        idx += 1

    print("已结束。")


if __name__ == "__main__":
    main()
