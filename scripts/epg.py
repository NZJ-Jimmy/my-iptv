"""產生自己的 EPG 節目單：從上游 XMLTV 挑出清單裡有的頻道，channel id 統一成本清單的頻道名稱。

這樣 m3u 的 tvg-id / tvg-name 與節目單 100% 對得上，不依賴播放器的模糊比對。
"""
from __future__ import annotations

import gzip
import io
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fetch import USER_AGENT


def _download(url: str, timeout: int = 60) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return data


def parse_time(s: str) -> datetime | None:
    """XMLTV 時間格式：20261203000000 +0800"""
    s = (s or "").strip()
    try:
        if len(s) > 14:
            return datetime.strptime(s, "%Y%m%d%H%M%S %z")
        return datetime.strptime(s[:14], "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def parse_xmltv(data: bytes) -> tuple[dict[str, list[str]], dict[str, list[ET.Element]]]:
    """回傳 ({epg_id: [display-name...]}, {epg_id: [programme...]})"""
    channels: dict[str, list[str]] = {}
    programmes: dict[str, list[ET.Element]] = {}
    for _, el in ET.iterparse(io.BytesIO(data), events=("end",)):
        if el.tag == "channel":
            names = [d.text.strip() for d in el.findall("display-name") if d.text and d.text.strip()]
            channels[el.get("id", "")] = names or [el.get("id", "")]
            el.clear()
        elif el.tag == "programme":
            programmes.setdefault(el.get("channel", ""), []).append(el)
    return channels, programmes


def build_epg(channel_names: list[str], sources: list[str], rules, *, days_before: int = 1,
              days_after: int = 3, log=print, now: datetime | None = None
              ) -> tuple[bytes | None, dict]:
    """回傳 (gzip 後的 XMLTV, 統計)。channel_names 是清單中的頻道名稱。"""
    wanted = {rules.channel_key(n): n for n in channel_names}
    matched: dict[str, list[ET.Element]] = {}     # 我方頻道名 → programmes
    now = now or datetime.now(timezone.utc)
    lo, hi = now - timedelta(days=days_before), now + timedelta(days=days_after)
    stats = {"sources": [], "channels": len(channel_names)}

    for url in sources:
        try:
            chans, progs = parse_xmltv(_download(url))
        except Exception as exc:  # noqa: BLE001
            stats["sources"].append({"url": url, "error": str(exc)[:200], "matched": 0})
            log(f"[epg] {url}: FAILED {exc}")
            continue
        added = 0
        for epg_id, names in chans.items():
            if not progs.get(epg_id):
                continue
            for raw in names + [epg_id]:
                key = rules.channel_key(rules.normalize_name(raw))
                ours = wanted.get(key)
                if ours and ours not in matched:   # 先列的來源優先
                    keep = []
                    for p in progs[epg_id]:
                        start, stop = parse_time(p.get("start")), parse_time(p.get("stop"))
                        if start and start <= hi and (stop or start) >= lo:
                            keep.append(p)
                    if keep:
                        matched[ours] = keep
                        added += 1
                    break
        stats["sources"].append({"url": url, "error": "", "matched": added})
        log(f"[epg] {url}: matched {added}")

    stats["matched"] = len(matched)
    if not matched:
        return None, stats

    tv = ET.Element("tv", {"generator-info-name": "my-iptv"})
    for name in sorted(matched):
        ch = ET.SubElement(tv, "channel", {"id": name})
        ET.SubElement(ch, "display-name", {"lang": "zh"}).text = name
    for name in sorted(matched):
        for p in sorted(matched[name], key=lambda e: e.get("start", "")):
            attrs = {"channel": name, "start": p.get("start", "")}
            if p.get("stop"):
                attrs["stop"] = p.get("stop")
            out = ET.SubElement(tv, "programme", attrs)
            for child in p:
                if child.tag in ("title", "sub-title", "desc", "category", "episode-num"):
                    out.append(child)
    xml = b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(tv, encoding="utf-8")
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as gz:   # mtime=0：內容不變時檔案也不變
        gz.write(xml)
    return buf.getvalue(), stats


def epg_is_fresh(path: Path, hours: float) -> bool:
    if not path.exists():
        return False
    age = datetime.now(timezone.utc).timestamp() - path.stat().st_mtime
    return age < hours * 3600
