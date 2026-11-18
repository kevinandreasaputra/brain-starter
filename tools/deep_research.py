#!/usr/bin/env python3
"""Deep research: web search -> clean markdown -> vault (stdlib only).

    python3 tools/deep_research.py search "sqlite fts5 bm25" --limit 5
    python3 tools/deep_research.py fetch https://example.com --out page.md
    python3 tools/deep_research.py extract --file saved.html
    python3 tools/deep_research.py research "celeron n4020 sqlite tuning" --limit 3 --save

No API keys. Search uses DuckDuckGo's HTML endpoint; be polite (1 request/second)
and respect robots.txt when you automate further. Research output is raw source
material, not verified fact — always keep the URLs.
"""

from __future__ import annotations

import argparse
import base64
import html
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

UA = "Mozilla/5.0 (X11; Linux x86_64) brain-research/1.0 (+local agent)"
SKIP_TAGS = {"script", "style", "nav", "footer", "header", "aside", "form", "noscript", "svg"}
BLOCK_TAGS = {"p", "div", "section", "article", "main", "table", "tr", "ul", "ol",
              "blockquote", "pre", "figure", "figcaption"}
MAX_BYTES = 2_000_000


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in SKIP_TAGS:
            self.skip += 1
            return
        if tag == "title":
            self._in_title = True
        if self.skip:
            return
        if tag in BLOCK_TAGS:
            self.parts.append("\n\n")
        elif tag == "br":
            self.parts.append("\n")
        elif tag == "li":
            self.parts.append("\n- ")
        elif re.fullmatch(r"h[1-6]", tag):
            self.parts.append("\n\n" + "#" * int(tag[1]) + " ")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in SKIP_TAGS:
            self.skip = max(0, self.skip - 1)
            return
        if tag == "title":
            self._in_title = False
        if self.skip:
            return
        if tag in BLOCK_TAGS or re.fullmatch(r"h[1-6]", tag):
            self.parts.append("\n\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
            return
        if self.skip:
            return
        text = re.sub(r"[ \t\r\f\v]+", " ", data)
        if text.strip():
            self.parts.append(text)


def html_to_markdown(raw: str) -> tuple[str, str]:
    """Return (title, readable markdown-ish text)."""
    parser = _TextExtractor()
    try:
        parser.feed(raw)
    except Exception:
        pass
    text = "".join(parser.parts)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n[ \t]+", "\n", text)
    return html.unescape(parser.title).strip(), text.strip()


def _decode(body: bytes, content_type: str) -> str:
    match = re.search(r"charset=([\w-]+)", content_type or "", re.I)
    encodings = [match.group(1)] if match else []
    head = body[:4096].decode("ascii", "ignore")
    meta = re.search(r'charset=["\']?([\w-]+)', head, re.I)
    if meta:
        encodings.append(meta.group(1))
    encodings += ["utf-8", "latin-1"]
    for encoding in encodings:
        try:
            return body.decode(encoding, "replace")
        except (LookupError, UnicodeDecodeError):
            continue
    return body.decode("utf-8", "replace")


def fetch(url: str, timeout: float = 15.0, max_chars: int = 20000) -> dict:
    if not re.match(r"^https?://", url, re.I):
        raise ValueError("only http(s) URLs are supported")
    request = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5",
        "Accept-Language": "en-US,en;q=0.8,id;q=0.7",
    })
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read(MAX_BYTES)
        content_type = response.headers.get("Content-Type", "")
        final_url = response.geturl()
    raw_text = _decode(raw, content_type)
    if "html" in content_type.lower() or "<html" in raw_text[:2000].lower():
        title, text = html_to_markdown(raw_text)
    else:
        title, text = "", raw_text.strip()
    return {"url": final_url, "title": title or url, "text": text[:max_chars],
            "chars": len(text), "content_type": content_type}


RESULT_A = [
    re.compile(r'<a[^>]*class="[^"]*result__a[^"]*"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.S | re.I),
    re.compile(r'<a[^>]*href="([^"]+)"[^>]*class="[^"]*result__a[^"]*"[^>]*>(.*?)</a>', re.S | re.I),
]
SNIPPET_RE = re.compile(r'<a[^>]*class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</a>', re.S | re.I)
BING_BLOCK = re.compile(r'<li class="b_algo".*?</li>', re.S | re.I)
BING_LINK = re.compile(r'<h2[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', re.S | re.I)
BING_SNIPPET = re.compile(r'<p[^>]*>(.*?)</p>', re.S | re.I)
TAG_RE = re.compile(r"<[^>]+>")


def _plain(fragment: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(TAG_RE.sub("", fragment))).strip()


def _unwrap_ddg(url: str) -> str:
    if url.startswith("//"):
        url = "https:" + url
    parsed = urllib.parse.urlsplit(url)
    if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
        target = urllib.parse.parse_qs(parsed.query).get("uddg")
        if target:
            return urllib.parse.unquote(target[0])
    return url


def _unwrap_bing(url: str) -> str:
    if url.startswith("//"):
        url = "https:" + url
    parsed = urllib.parse.urlsplit(url)
    if "bing.com" in parsed.netloc and parsed.path.startswith("/ck/"):
        target = urllib.parse.parse_qs(parsed.query).get("u", [""])[0]
        if target.startswith("a1"):
            data = target[2:]
            data += "=" * (-len(data) % 4)
            try:
                return base64.urlsafe_b64decode(data).decode("utf-8", "replace")
            except (ValueError, TypeError):
                pass
    return url


def _search_ddg(query: str, limit: int, timeout: float) -> list[dict]:
    data = urllib.parse.urlencode({"q": query, "kl": "wt-wt"}).encode()
    request = urllib.request.Request(
        "https://html.duckduckgo.com/html/", data=data,
        headers={"User-Agent": UA, "Content-Type": "application/x-www-form-urlencoded",
                 "Accept-Language": "en-US,en;q=0.8"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        page = response.read(MAX_BYTES).decode("utf-8", "replace")

    links: list[tuple[str, str]] = []
    for pattern in RESULT_A:
        for match in pattern.finditer(page):
            url = _unwrap_ddg(html.unescape(match.group(1)))
            title = _plain(match.group(2))
            if url.startswith("http") and title and all(url != u for u, _ in links):
                links.append((url, title))
        if links:
            break
    snippets = [_plain(m) for m in SNIPPET_RE.findall(page)]

    results = []
    for index, (url, title) in enumerate(links[:limit]):
        results.append({"url": url, "title": title,
                        "snippet": snippets[index] if index < len(snippets) else ""})
    return results


def _search_bing(query: str, limit: int, timeout: float) -> list[dict]:
    params = urllib.parse.urlencode({"q": query, "count": max(limit, 5), "setlang": "en"})
    request = urllib.request.Request(
        f"https://www.bing.com/search?{params}",
        headers={"User-Agent": UA, "Accept": "text/html", "Accept-Language": "en-US,en;q=0.8"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        page = response.read(MAX_BYTES).decode("utf-8", "replace")

    results = []
    for block in BING_BLOCK.findall(page):
        match = BING_LINK.search(block)
        if not match:
            continue
        url = _unwrap_bing(html.unescape(match.group(1)))
        title = _plain(match.group(2))
        if not url.startswith("http") or not title:
            continue
        if any(url == row["url"] for row in results):
            continue
        snippet_match = BING_SNIPPET.search(block)
        results.append({"url": url, "title": title,
                        "snippet": _plain(snippet_match.group(1)) if snippet_match else ""})
        if len(results) >= limit:
            break
    return results


def search(query: str, limit: int = 5, timeout: float = 12.0,
           engine: str = "auto") -> list[dict]:
    """Try engines in order; return the first non-empty result set."""
    engines = ["bing", "ddg"] if engine == "auto" else [engine]
    errors = []
    for name in engines:
        try:
            rows = _search_bing(query, limit, timeout) if name == "bing" \
                else _search_ddg(query, limit, timeout)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            errors.append(f"{name}: {exc}")
            continue
        if rows:
            return rows
    if errors and len(errors) == len(engines):
        raise RuntimeError("all search engines failed (" + "; ".join(errors) + ")")
    return []


def research(query: str, limit: int = 3, save: bool = False, out: str | None = None,
             max_chars: int = 5000, engine: str = "auto") -> dict:
    results = search(query, limit=limit, engine=engine)
    if not results:
        return {"query": query, "results": [], "markdown": "", "saved": None,
                "error": "no search results (network blocked or endpoints changed)"}

    blocks = [f"# Research: {query}", "",
              f"retrieved: {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())} · "
              f"engine: {engine} · results: {len(results)}", ""]
    fetched = []
    for index, result in enumerate(results, 1):
        entry = {"url": result["url"], "title": result["title"], "snippet": result["snippet"],
                 "text": "", "error": None}
        try:
            page = fetch(result["url"], max_chars=max_chars)
            entry["text"] = page["text"]
        except (urllib.error.URLError, ValueError, OSError, TimeoutError) as exc:
            entry["error"] = str(exc)
        blocks += [f"## {index}. {result['title']}", result["url"], ""]
        if result["snippet"]:
            blocks += [f"> {result['snippet']}", ""]
        if entry["text"]:
            blocks += [entry["text"], ""]
        else:
            blocks += [f"(fetch failed: {entry['error']})", ""]
        fetched.append(entry)
        time.sleep(0.7)

    markdown = "\n".join(blocks).strip() + "\n"
    saved = None
    if save:
        from core import vault
        saved = vault.add("reference", f"Research: {query}", "research,web",
                          markdown, root=ROOT)
    if out:
        Path(out).expanduser().write_text(markdown, encoding="utf-8")
    return {"query": query, "results": fetched, "markdown": markdown, "saved": saved}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="deep research: search + extract + vault")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("search", help="search the web, print title/url/snippet")
    sp.add_argument("query")
    sp.add_argument("--limit", type=int, default=5)
    sp.add_argument("--engine", choices=["auto", "bing", "ddg"], default="auto")
    sp.add_argument("--json", action="store_true")

    fp = sub.add_parser("fetch", help="fetch one URL as markdown")
    fp.add_argument("url")
    fp.add_argument("--out", default=None)
    fp.add_argument("--max-chars", type=int, default=20000)
    fp.add_argument("--json", action="store_true")

    ep = sub.add_parser("extract", help="convert a local HTML file to markdown")
    ep.add_argument("--file", required=True)
    ep.add_argument("--out", default=None)
    ep.add_argument("--json", action="store_true")

    rp = sub.add_parser("research", help="search + fetch top results + optionally save to vault")
    rp.add_argument("query")
    rp.add_argument("--limit", type=int, default=3)
    rp.add_argument("--save", action="store_true", help="store in vault/references and index")
    rp.add_argument("--engine", choices=["auto", "bing", "ddg"], default="auto")
    rp.add_argument("--out", default=None)
    rp.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)

    try:
        if args.cmd == "search":
            rows = search(args.query, limit=args.limit, engine=args.engine)
            if args.json:
                print(json.dumps(rows, indent=2, ensure_ascii=False))
            elif not rows:
                print("no results (network blocked or endpoint changed)")
            for index, row in enumerate(rows, 1):
                print(f"{index}. {row['title']}\n   {row['url']}\n   {row['snippet'][:180]}")
            return 0

        if args.cmd == "fetch":
            data = fetch(args.url, max_chars=args.max_chars)
            if args.out:
                Path(args.out).expanduser().write_text(
                    f"# {data['title']}\n\n{data['url']}\n\n{data['text']}\n", encoding="utf-8")
            if args.json:
                print(json.dumps({k: v for k, v in data.items() if k != "text"},
                                 indent=2, ensure_ascii=False))
            else:
                print(data["text"] if not args.out else
                      f"saved {data['chars']} chars -> {args.out}")
            return 0

        if args.cmd == "extract":
            raw = Path(args.file).expanduser().read_text(encoding="utf-8", errors="replace")
            title, text = html_to_markdown(raw)
            markdown = f"# {title or Path(args.file).stem}\n\n{text}\n"
            if args.out:
                Path(args.out).expanduser().write_text(markdown, encoding="utf-8")
            if args.json:
                print(json.dumps({"title": title, "chars": len(text),
                                  "markdown": markdown if not args.out else None},
                                 indent=2, ensure_ascii=False))
            else:
                print(markdown if not args.out else f"wrote {len(markdown)} chars -> {args.out}")
            return 0

        if args.cmd == "research":
            result = research(args.query, limit=args.limit, save=args.save, out=args.out,
                              engine=args.engine)
            if args.json:
                payload = {k: v for k, v in result.items() if k != "markdown"}
                payload["chars"] = len(result["markdown"])
                print(json.dumps(payload, indent=2, ensure_ascii=False))
            else:
                print(result["markdown"] if not args.out else
                      f"wrote {len(result['markdown'])} chars -> {args.out}")
                if result.get("saved"):
                    print(f"saved to vault: {result['saved']['id']} · {result['saved']['path']}")
            return 0 if result["results"] else 1
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print(f"error: network request failed: {exc}", file=sys.stderr)
        return 1
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
