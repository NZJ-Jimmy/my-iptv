"""輸出 m3u / txt / 報告。"""
from __future__ import annotations

import re
from pathlib import Path


def _natural_key(name: str):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


def sort_channels(channels: list[dict], group_order: list[str]) -> list[dict]:
    order = {g: i for i, g in enumerate(group_order)}
    return sorted(channels, key=lambda c: (order.get(c["group"], len(order)), _natural_key(c["name"])))


def _attr(v: str) -> str:
    return v.replace('"', "'")


def to_m3u(channels: list[dict], epg: list[str] | None = None, per_channel: int | None = None) -> str:
    head = "#EXTM3U"
    if epg:
        head += f' x-tvg-url="{",".join(epg)}"'
    lines = [head]
    for ch in channels:
        # tvg-id 用頻道名稱：與 output/epg.xml.gz 的 channel id 一致，也方便播放器用名稱比對公開節目單
        attrs = [f'tvg-id="{_attr(ch["name"])}"', f'tvg-name="{_attr(ch["name"])}"']
        if ch.get("logo"):
            attrs.append(f'tvg-logo="{_attr(ch["logo"])}"')
        attrs.append(f'group-title="{_attr(ch["group"])}"')
        # 同名多條 = 備用線路；per_channel=1 時只列第一條，也就是最高清且最快的那條（給會顯示成重複頻道的播放器）
        for url in ch["urls"][:per_channel]:
            lines.append(f'#EXTINF:-1 {" ".join(attrs)},{ch["name"]}')
            lines.append(url)
    return "\n".join(lines) + "\n"


def to_txt(channels: list[dict]) -> str:
    lines: list[str] = []
    current = None
    for ch in channels:
        if ch["group"] != current:
            if lines:
                lines.append("")
            lines.append(f'{ch["group"]},#genre#')
            current = ch["group"]
        for url in ch["urls"]:
            lines.append(f'{ch["name"]},{url}')
    return "\n".join(lines) + "\n"


def select_for_output(channels: list[dict], spec, rules) -> list[dict]:
    if spec == "all":
        return channels
    if spec == "cantonese":
        return [c for c in channels if rules.is_cantonese(c)]
    wanted = set(spec)
    return [c for c in channels if c["group"] in wanted]


def write_outputs(out_dir: Path, channels: list[dict], rules, cfg: dict) -> dict[str, int]:
    out_dir.mkdir(parents=True, exist_ok=True)
    settings = cfg.get("settings", {})
    epg = settings.get("epg", [])
    ordered = sort_channels([c for c in channels if c["urls"]], cfg.get("group_order", []))
    counts = {}
    for fname, spec in cfg.get("outputs", {"all.m3u": "all"}).items():
        subset = select_for_output(ordered, spec, rules)
        stem = Path(fname).stem
        (out_dir / f"{stem}.m3u").write_text(to_m3u(subset, epg), encoding="utf-8")
        (out_dir / f"{stem}-single.m3u").write_text(to_m3u(subset, epg, 1), encoding="utf-8")
        (out_dir / f"{stem}.txt").write_text(to_txt(subset), encoding="utf-8")
        counts[stem] = len(subset)
    return counts


def write_report(path: Path, *, generated: str, source_stats: list[dict], channels: list[dict],
                 counts: dict[str, int], checked: int, alive: int, checking: bool,
                 epg: dict | None = None) -> None:
    by_group: dict[str, int] = {}
    streams = 0
    for c in channels:
        if c["urls"]:
            by_group[c["group"]] = by_group.get(c["group"], 0) + 1
            streams += len(c["urls"])
    lines = [
        "# 更新報告",
        "",
        f"- 產生時間：{generated}",
        f"- 可用頻道：**{sum(by_group.values())}**，線路 {streams} 條",
    ]
    if checking:
        rate = f"{alive / checked:.0%}" if checked else "-"
        lines.append(f"- 本次測活：{alive}/{checked} 通過（{rate}）")
    else:
        lines.append("- 本次未測活（--no-check）")
    if epg and epg.get("channels"):
        lines.append(f"- 節目單：{epg['matched']}/{epg['channels']} 個頻道有節目資料"
                     f"（`epg.xml.gz`，{epg.get('built', '')} 產生）")
    tiers: dict[int, int] = {}
    for c in channels:
        if c["urls"]:
            q = c.get("quality", 0)
            tiers[q] = tiers.get(q, 0) + 1
    if checking and any(tiers):
        label = {0: "未知"}
        parts = [f"{label.get(q, f'{q}p')} {n}" for q, n in sorted(tiers.items(), key=lambda x: -x[0])]
        lines.append(f"- 最佳線路清晰度：{'、'.join(parts)}")
    lines += ["", "## 輸出檔案", "", "| 檔案 | 頻道數 |", "|---|---|"]
    lines += [f"| `{k}.m3u` / `{k}-single.m3u` / `{k}.txt` | {v} |" for k, v in counts.items()]
    lines += ["", "## 分組", "", "| 分組 | 頻道數 |", "|---|---|"]
    lines += [f"| {k} | {v} |" for k, v in sorted(by_group.items(), key=lambda x: -x[1])]
    lines += ["", "## 來源", "", "| 來源 | 條目 | 狀態 |", "|---|---|---|"]
    for s in source_stats:
        status = "✅" if not s["error"] else f"❌ {s['error']}"
        lines.append(f"| [{s['name']}]({s['url']}) | {s['count']} | {status} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
