"""下載並解析上游 m3u / txt 清單。"""
from __future__ import annotations

import re
import urllib.request
from dataclasses import dataclass, field

USER_AGENT = "Mozilla/5.0 (my-iptv playlist builder)"
ATTR_RE = re.compile(r'([\w-]+)="([^"]*)"')


@dataclass
class Entry:
    name: str
    url: str
    group: str = ""
    logo: str = ""
    tvg_id: str = ""
    language: str = ""
    country: str = ""
    source: str = ""
    region: str = ""          # 來源層級的地區提示
    check: bool = True
    extra: dict = field(default_factory=dict)


def parse_m3u(text: str, source: str = "") -> list[Entry]:
    entries: list[Entry] = []
    pending: dict | None = None
    for raw in text.splitlines():
        line = raw.strip().lstrip("﻿")
        if not line:
            continue
        if line.startswith("#EXTINF"):
            # 屬性值內可能含逗號，所以名稱取「最後一個屬性之後」的第一個逗號後面
            matches = list(ATTR_RE.finditer(line))
            tail = line[matches[-1].end():] if matches else line
            name = tail.split(",", 1)[1] if "," in tail else ""
            attrs = {m.group(1): m.group(2) for m in matches}
            pending = {"name": name.strip(), "attrs": attrs}
        elif line.startswith("#"):
            continue
        elif pending is not None:
            a = pending["attrs"]
            entries.append(Entry(
                name=pending["name"] or a.get("tvg-name", ""),
                url=line,
                group=a.get("group-title", ""),
                logo=a.get("tvg-logo", ""),
                tvg_id=a.get("tvg-id", ""),
                language=a.get("tvg-language", ""),
                country=a.get("tvg-country", ""),
                source=source,
            ))
            pending = None
    return entries


def parse_txt(text: str, source: str = "") -> list[Entry]:
    entries: list[Entry] = []
    group = ""
    for raw in text.splitlines():
        line = raw.strip().lstrip("﻿")
        if not line or line.startswith("#") or "," not in line:
            continue
        name, _, rest = line.partition(",")
        rest = rest.strip()
        if rest.startswith("#genre#"):
            group = name.strip()
            continue
        # 一行多個網址以 # 分隔（DIYP 慣例）
        for url in rest.split("#"):
            url = url.strip()
            if "://" in url:
                entries.append(Entry(name=name.strip(), url=url, group=group, source=source))
    return entries


def download(url: str, timeout: int = 30) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def parse(text: str, kind: str, source: str = "") -> list[Entry]:
    if kind == "txt" or (kind == "auto" and "#EXTM3U" not in text[:2000]):
        return parse_txt(text, source)
    return parse_m3u(text, source)


def fetch_sources(sources: list[dict], log=print) -> tuple[list[Entry], list[dict]]:
    """回傳 (所有條目, 每個來源的統計)。單一來源失敗不影響其他來源。"""
    all_entries: list[Entry] = []
    stats = []
    for src in sources:
        if not src.get("enabled", True):
            continue
        name = src["name"]
        try:
            text = download(src["url"])
            items = parse(text, src.get("type", "auto"), name)
            for e in items:
                e.region = src.get("region", "")
                e.check = src.get("check", True)
                e.extra["chinese_source"] = src.get("chinese", False)
            all_entries.extend(items)
            stats.append({"name": name, "url": src["url"], "count": len(items), "error": ""})
            log(f"[fetch] {name}: {len(items)}")
        except Exception as exc:  # noqa: BLE001
            stats.append({"name": name, "url": src["url"], "count": 0, "error": str(exc)[:200]})
            log(f"[fetch] {name}: FAILED {exc}")
    return all_entries, stats
