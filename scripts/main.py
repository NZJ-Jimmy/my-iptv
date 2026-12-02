"""產生 IPTV 清單：抓取 → 篩選/正規化 → 測活 → 輸出。

用法：
    python scripts/main.py              # 完整流程（含測活）
    python scripts/main.py --no-check   # 不測活，只驗證解析與輸出
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from check import check_all  # noqa: E402
from export import write_outputs, write_report  # noqa: E402
from fetch import fetch_sources  # noqa: E402
from normalize import Rules, build_channels  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def load_yaml(p: Path) -> dict:
    return yaml.safe_load(p.read_text(encoding="utf-8")) or {}


def load_blocklist(p: Path) -> list[str]:
    if not p.exists():
        return []
    return [l.strip() for l in p.read_text(encoding="utf-8").splitlines()
            if l.strip() and not l.strip().startswith("#")]


def select_streams(channels: dict, results: dict, health: dict, settings: dict, now: int) -> None:
    """依測活結果與歷史健康狀態，為每個頻道挑出最終線路（寫入 ch['urls']）。"""
    keep_n = settings.get("max_sources_per_channel", 3)
    limit = settings.get("max_candidates_per_channel", 20)
    threshold = settings.get("fail_threshold", 2)
    for ch in channels.values():
        ranked = []
        for s in ch["streams"][:limit]:
            url = s["url"]
            if not s["check"]:
                ranked.append((1, 99.0, url))
                continue
            if url not in results:
                continue
            ok, latency, _ = results[url]
            h = health.setdefault(url, {"fail": 0})
            if ok:
                h.update(fail=0, last_ok=now, latency=round(latency, 3))
                ranked.append((0, latency, url))
            else:
                h["fail"] = h.get("fail", 0) + 1
                # 以前可用過、且尚未連續失敗到門檻 → 暫時保留（避免網路抖動誤刪）
                if h.get("last_ok") and h["fail"] < threshold:
                    ranked.append((2, h.get("latency", 99.0), url))
        ranked.sort()
        ch["urls"] = [u for _, _, u in ranked[:keep_n]]


def prune_health(health: dict, keep_urls: set[str], now: int, days: int = 14) -> dict:
    cutoff = now - days * 86400
    return {u: h for u, h in health.items() if u in keep_urls or h.get("last_ok", 0) > cutoff}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-check", action="store_true", help="不測活")
    ap.add_argument("--config", default=str(ROOT / "config"))
    ap.add_argument("--out", default=str(ROOT / "output"))
    ap.add_argument("--state", default=str(ROOT / "state" / "health.json"))
    args = ap.parse_args(argv)

    cfg_dir = Path(args.config)
    sources = load_yaml(cfg_dir / "sources.yaml").get("sources", [])
    cfg = load_yaml(cfg_dir / "channels.yaml")
    rules = Rules(cfg, load_blocklist(cfg_dir / "blocklist.txt"))
    settings = rules.settings

    entries, source_stats = fetch_sources(sources)
    if not entries:
        print("沒有抓到任何條目，保留舊輸出不覆蓋", file=sys.stderr)
        return 1
    channels = build_channels(entries, rules)

    now = int(time.time())
    state_path = Path(args.state)
    health = json.loads(state_path.read_text()) if state_path.exists() else {}
    checked = alive = 0

    if args.no_check:
        keep_n = settings.get("max_sources_per_channel", 3)
        for ch in channels.values():
            ch["urls"] = [s["url"] for s in ch["streams"][:keep_n]]
    else:
        limit = settings.get("max_candidates_per_channel", 20)
        urls = sorted({s["url"] for ch in channels.values()
                       for s in ch["streams"][:limit] if s["check"]})
        print(f"[check] testing {len(urls)} urls")
        results = asyncio.run(check_all(urls, timeout=settings.get("timeout", 8),
                                        concurrency=settings.get("concurrency", 128)))
        checked, alive = len(results), sum(1 for r in results.values() if r[0])
        select_streams(channels, results, health, settings, now)
        state_path.parent.mkdir(parents=True, exist_ok=True)
        health = prune_health(health, set(urls), now)
        state_path.write_text(json.dumps(health, ensure_ascii=False, indent=0, sort_keys=True))

    final = list(channels.values())
    if not any(c["urls"] for c in final):
        print("沒有任何可用頻道，保留舊輸出不覆蓋", file=sys.stderr)
        return 1
    out_dir = Path(args.out)
    counts = write_outputs(out_dir, final, rules, cfg)
    generated = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M (UTC+8)")
    write_report(out_dir / "report.md", generated=generated, source_stats=source_stats,
                 channels=final, counts=counts, checked=checked, alive=alive,
                 checking=not args.no_check)
    print(f"[export] {counts}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
