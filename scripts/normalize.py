"""篩選中文頻道、名稱正規化、分組。"""
from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlsplit

from fetch import Entry

try:
    from opencc import OpenCC
    _t2s = OpenCC("t2s").convert
except Exception:  # noqa: BLE001  opencc 不存在時仍可運作，只是繁簡不合併
    def _t2s(s: str) -> str:
        return s

CJK_RE = re.compile(r"[一-鿿]")
# iptv-org 常見的「英文名 (中文名)」寫法 → 取中文名，方便合併與對應節目單
BILINGUAL_RE = re.compile(r"^[^\u4e00-\u9fff]+?\s*[(（]([^()（）]*[\u4e00-\u9fff][^()（）]*)[)）]\s*$")
ALLOWED_SCHEMES = {"http", "https"}
LOCAL_SUFFIX_RE = re.compile(r"(?:电视台|综合频道|综合台|综合)$")


def load_alias_table(path) -> dict[str, str]:
    """讀 aliases.txt：每行「統一名稱,別名1,別名2」→ {別名: 統一名稱}（統一名稱自己也算）。"""
    table: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return table
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        names = [n.strip() for n in re.split(r"[,，]", line) if n.strip()]
        for alias in names:
            table[alias] = names[0]
    return table


def to_simplified(s: str) -> str:
    return _t2s(s)


class Rules:
    """把 channels.yaml 編譯成可用的規則物件。"""

    def __init__(self, cfg: dict, blocklist: list[str] | None = None,
                 alias_table: dict[str, str] | None = None):
        self.cfg = cfg
        # 別名表：channel_key(別名) → 統一名稱
        self.alias_table = {self.channel_key(to_simplified(k)): to_simplified(v)
                            for k, v in (alias_table or {}).items()}
        self.settings = cfg.get("settings", {})
        cf = cfg.get("chinese_filter", {})
        self.languages = {x.lower() for x in cf.get("languages", [])}
        self.countries = {x.upper() for x in cf.get("countries", [])}
        self.group_kw = [x.lower() for x in cf.get("group_keywords", [])]
        self.name_kw = [x.lower() for x in cf.get("name_keywords", [])]
        self.strip = [re.compile(p, re.I) for p in cfg.get("strip_patterns", [])]
        self.aliases = [(re.compile(p, re.I), r) for p, r in cfg.get("aliases", [])]
        self.groups = []
        for g in cfg.get("groups", []):
            self.groups.append({
                "title": g["title"],
                **{k: re.compile(g[k], re.I) for k in ("name", "region", "group") if k in g},
            })
        cant = cfg.get("cantonese", {})
        self.cant_groups = set(cant.get("groups", []))
        self.cant_name = re.compile(cant["name"], re.I) if cant.get("name") else None
        self.cant_langs = {x.lower() for x in cant.get("languages", [])}
        self.blocklist = [b for b in (blocklist or []) if b]

    # ---------- 篩選 ----------
    def is_blocked(self, e: Entry) -> bool:
        hay = f"{e.name}\n{e.url}\n{e.group}"
        return any(b in hay for b in self.blocklist)

    def is_chinese(self, e: Entry) -> bool:
        if e.extra.get("chinese_source"):
            return True
        langs = {x.strip().lower() for x in re.split(r"[;,]", e.language) if x.strip()}
        if langs & self.languages:
            return True
        countries = {x.strip().upper() for x in re.split(r"[;,]", e.country) if x.strip()}
        if countries & self.countries:
            return True
        g = e.group.lower()
        if any(k.lower() in g for k in self.group_kw):
            return True
        if CJK_RE.search(e.name):
            return True
        n = e.name.lower()
        return any(k in n for k in self.name_kw)

    # ---------- 名稱 ----------
    def normalize_name(self, name: str) -> str:
        s = to_simplified(name).strip()
        s = s.replace("＋", "+").replace("　", " ")
        for p in self.strip:
            s = p.sub("", s).strip()
        m = BILINGUAL_RE.match(s)   # 先去掉 (1080p) 等標記，才看得出「英文名 (中文名)」
        if m:
            s = m.group(1).strip()
            for p in self.strip:
                s = p.sub("", s).strip()
        hit = self.alias_table.get(self.channel_key(s))
        if hit:
            return hit
        for p, repl in self.aliases:
            if p.search(s):
                s = p.sub(repl, s)
                break
        s = re.sub(r"\s+", " ", s).strip()
        s = self.alias_table.get(self.channel_key(s), s)
        return s or name.strip()

    @staticmethod
    def channel_key(name: str) -> str:
        """合併/比對用的鍵：不分大小寫、忽略空白與結尾的「台」（三立新闻 = 三立新闻台）。

        地方台常見同一頻道有「X」「X综合」「X电视台」「X新闻综合」「X新闻」幾種寫法，
        結尾的「综合」「电视台」也忽略，讓它們合併成一個頻道。
        """
        k = re.sub(r"[\s\-_·]", "", name).lower()
        for _ in range(2):
            k2 = LOCAL_SUFFIX_RE.sub("", k)
            if len(k2) >= 2 and CJK_RE.search(k2):
                k = k2
        if len(k) > 3 and k.endswith("台"):
            k = k[:-1]
        return k

    # ---------- 分組 ----------
    def classify(self, name: str, e: Entry) -> str:
        region = (e.country.split(";")[0].strip().upper() if e.country else "") or e.region.upper()
        group = to_simplified(e.group)
        # 先只看名稱（最可靠），再看地區，最後看原始分組
        for field, value in (("name", name), ("region", region), ("group", group)):
            if not value:
                continue
            for g in self.groups:
                if field in g and g[field].search(value):
                    return g["title"]
        return "其他"

    def is_cantonese(self, ch: dict) -> bool:
        if ch["group"] in self.cant_groups:
            return True
        if self.cant_name and self.cant_name.search(ch["name"]):
            return True
        return bool({x.lower() for x in ch.get("languages", [])} & self.cant_langs)


def is_playable_url(url: str) -> bool:
    """排除非 http(s)、內網、組播位址。"""
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if parts.scheme.lower() not in ALLOWED_SCHEMES or not parts.hostname:
        return False
    host = parts.hostname
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host not in {"localhost"} and "." in host
    return not (ip.is_private or ip.is_loopback or ip.is_multicast or ip.is_link_local
                or ip.is_reserved or ip.is_unspecified)


def build_channels(entries: list[Entry], rules: Rules, log=print) -> dict[str, dict]:
    """篩選 + 正規化 + 依名稱合併。回傳 {頻道名: channel}。"""
    channels: dict[str, dict] = {}
    dropped = {"blocked": 0, "not_chinese": 0, "bad_url": 0}
    seen_urls: set[tuple[str, str]] = set()
    for e in entries:
        if rules.is_blocked(e):
            dropped["blocked"] += 1
            continue
        if not rules.is_chinese(e):
            dropped["not_chinese"] += 1
            continue
        if not is_playable_url(e.url):
            dropped["bad_url"] += 1
            continue
        name = rules.normalize_name(e.name)
        key = rules.channel_key(name)
        ch = channels.get(key)
        if ch is None:
            ch = channels[key] = {
                "name": name,
                "group": rules.classify(name, e),
                "logo": e.logo,
                "tvg_id": e.tvg_id,
                "languages": [],
                "streams": [],
            }
        if not ch["logo"] and e.logo:
            ch["logo"] = e.logo
        if not ch["tvg_id"] and e.tvg_id:
            ch["tvg_id"] = e.tvg_id
        for lang in re.split(r"[;,]", e.language):
            if lang.strip() and lang.strip() not in ch["languages"]:
                ch["languages"].append(lang.strip())
        if (key, e.url) in seen_urls:
            continue
        seen_urls.add((key, e.url))
        ch["streams"].append({"url": e.url, "source": e.source, "check": e.check})
    log(f"[normalize] channels={len(channels)} dropped={dropped}")
    return channels
