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
        attrs = [f'tvg-name="{_attr(ch["name"])}"']
        if ch.get("tvg_id"):
            attrs.insert(0, f'tvg-id="{_attr(ch["tvg_id"])}"')
        if ch.get("logo"):
            attrs.append(f'tvg-logo="{_attr(ch["logo"])}"')
        attrs.append(f'group-title="{_attr(ch["group"])}"')
        # 同名多源：多數 m3u 播放器會顯示成重複頻道，所以預設只列最快的一條（m3u_sources_per_channel）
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
    m3u_n = settings.get("m3u_sources_per_channel") or None
    ordered = sort_channels([c for c in channels if c["urls"]], cfg.get("group_order", []))
    counts = {}
    for fname, spec in cfg.get("outputs", {"all.m3u": "all"}).items():
        subset = select_for_output(ordered, spec, rules)
        stem = Path(fname).stem
        (out_dir / f"{stem}.m3u").write_text(to_m3u(subset, epg, m3u_n), encoding="utf-8")
        (out_dir / f"{stem}.txt").write_text(to_txt(subset), encoding="utf-8")
        counts[stem] = len(subset)
    return counts


def write_report(path: Path, *, generated: str, source_stats: list[dict], channels: list[dict],
                 counts: dict[str, int], checked: int, alive: int, checking: bool) -> None:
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
    lines += ["", "## 輸出檔案", "", "| 檔案 | 頻道數 |", "|---|---|"]
    lines += [f"| `{k}.m3u` / `{k}.txt` | {v} |" for k, v in counts.items()]
    lines += ["", "## 分組", "", "| 分組 | 頻道數 |", "|---|---|"]
    lines += [f"| {k} | {v} |" for k, v in sorted(by_group.items(), key=lambda x: -x[1])]
    lines += ["", "## 來源", "", "| 來源 | 條目 | 狀態 |", "|---|---|---|"]
    for s in source_stats:
        status = "✅" if not s["error"] else f"❌ {s['error']}"
        lines.append(f"| [{s['name']}]({s['url']}) | {s['count']} | {status} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
