"""產生 IPTV 清單：抓取 → 篩選/正規化 → 測活 → 輸出。

用法：
    python scripts/main.py              # 完整流程（含測活）
    python scripts/main.py --no-check   # 不測活，只驗證解析與輸出
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from check import PLACEHOLDER_REASONS, check_all, resolution_tier  # noqa: E402
from epg import build_epg  # noqa: E402
from export import write_outputs, write_report  # noqa: E402
from fetch import fetch_sources  # noqa: E402
from normalize import Rules, build_channels, load_alias_table  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def load_yaml(p: Path) -> dict:
    return yaml.safe_load(p.read_text(encoding="utf-8")) or {}


def load_blocklist(p: Path) -> list[str]:
    if not p.exists():
        return []
    return [l.strip() for l in p.read_text(encoding="utf-8").splitlines()
            if l.strip() and not l.strip().startswith("#")]


def flag_shared_content(channels: dict, results: dict, min_channels: int = 3, log=print) -> int:
    """同一段樣本內容出現在很多不同頻道 → 是「無訊號/已失效」之類的佔位影片，全部判為失效。

    正常直播同一時間在不同頻道不可能下載到一模一樣的位元組。
    """
    owners: dict[str, set[str]] = {}
    for key, ch in channels.items():
        for s in ch["streams"]:
            r = results.get(s["url"])
            if r is not None and r.ok and r.fingerprint:
                owners.setdefault(r.fingerprint, set()).add(key)
    bad = {fp for fp, keys in owners.items() if len(keys) >= min_channels}
    n = 0
    for r in results.values():
        if r.ok and r.fingerprint in bad:
            r.ok, r.reason = False, "shared placeholder"
            n += 1
    if n:
        log(f"[check] {n} urls dropped as shared placeholder content ({len(bad)} distinct clips)")
    return n


def _rank_key(status: int, height: int, latency: float, url: str):
    # 先看狀態（本次可用 > 不測活 > 暫時保留），再看清晰度（高的在前），最後看速度（快的在前）
    return status, -resolution_tier(height), latency, url


def select_streams(channels: dict, results: dict, health: dict, settings: dict, now: int) -> None:
    """依測活結果與歷史健康狀態，為每個頻道挑出最終線路（寫入 ch['urls'] 與 ch['quality']）。

    排序：最清晰的在前，同級清晰度再比速度，所以第一條（-single 版唯一保留的那條）就是「最高清且最快」。
    """
    keep_n = settings.get("max_sources_per_channel", 3)
    limit = settings.get("max_candidates_per_channel", 20)
    threshold = settings.get("fail_threshold", 2)
    min_height = settings.get("min_height", 0)
    for ch in channels.values():
        ranked = []
        for s in ch["streams"][:limit]:
            url = s["url"]
            if not s["check"]:
                ranked.append(_rank_key(1, 0, 99.0, url))
                continue
            if url not in results:
                continue
            r = results[url]
            h = health.setdefault(url, {"fail": 0})
            if r.ok:
                h.update(fail=0, last_ok=now, latency=round(r.latency, 3))
                if r.height:
                    h["height"] = r.height
                ranked.append(_rank_key(0, r.height or h.get("height", 0), r.latency, url))
            else:
                h["fail"] = h.get("fail", 0) + 1
                # 以前可用過、且尚未連續失敗到門檻 → 暫時保留（避免網路抖動誤刪）
                # 被判定為佔位影片的不保留
                if (h.get("last_ok") and h["fail"] < threshold
                        and r.reason not in PLACEHOLDER_REASONS):
                    ranked.append(_rank_key(2, h.get("height", 0), h.get("latency", 99.0), url))
        if min_height:
            # 軟性門檻：頻道有夠清晰的線路時，才把低於門檻的線路剔除；全都不夠清晰就照樣保留
            hd = [x for x in ranked if -x[1] >= resolution_tier(min_height)]
            if hd:
                ranked = [x for x in ranked if -x[1] >= resolution_tier(min_height) or -x[1] == 0]
        ranked.sort()
        best = ranked[:keep_n]
        ch["urls"] = [x[3] for x in best]
        ch["quality"] = -best[0][1] if best else 0


def prune_health(health: dict, keep_urls: set[str], now: int, days: int = 14) -> dict:
    cutoff = now - days * 86400
    return {u: h for u, h in health.items() if u in keep_urls or h.get("last_ok", 0) > cutoff}


def update_epg(channels: list[dict], rules, settings: dict, out_dir: Path, meta_path: Path,
               now: int, generated: str, force: bool) -> dict | None:
    """每 epg_refresh_hours 重建一次 output/epg.xml.gz；其餘時候沿用上次的統計。"""
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    hours = settings.get("epg_refresh_hours", 20)
    epg_file = out_dir / "epg.xml.gz"
    # 節目單來源或名稱規則改了就立即重建，否則每 epg_refresh_hours 重建一次
    cfg_hash = hashlib.sha1(json.dumps([settings.get("epg_sources", []), rules.cfg.get("aliases", []),
                                        rules.cfg.get("strip_patterns", []), sorted(rules.alias_table.items())],
                                       ensure_ascii=False).encode()).hexdigest()[:12]
    if (not force and epg_file.exists() and meta.get("config") == cfg_hash
            and now - meta.get("built_ts", 0) < hours * 3600):
        print("[epg] still fresh, skip")
        return meta
    names = [c["name"] for c in channels if c["urls"]]
    data, stats = build_epg(names, settings.get("epg_sources", []), rules,
                            days_after=settings.get("epg_days_after", 3))
    if data is None:
        print("[epg] no data, keep previous file")
        return meta
    epg_file.write_bytes(data)
    meta = {"built_ts": now, "built": generated, "config": cfg_hash, "matched": stats["matched"],
            "channels": stats["channels"], "sources": stats["sources"]}
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=1))
    return meta


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-check", action="store_true", help="不測活")
    ap.add_argument("--no-epg", action="store_true", help="不產生節目單")
    ap.add_argument("--force-epg", action="store_true", help="無視更新間隔，強制重建節目單")
    ap.add_argument("--config", default=str(ROOT / "config"))
    ap.add_argument("--out", default=str(ROOT / "output"))
    ap.add_argument("--state", default=str(ROOT / "state" / "health.json"))
    args = ap.parse_args(argv)

    cfg_dir = Path(args.config)
    sources = load_yaml(cfg_dir / "sources.yaml").get("sources", [])
    cfg = load_yaml(cfg_dir / "channels.yaml")
    rules = Rules(cfg, load_blocklist(cfg_dir / "blocklist.txt"),
                  load_alias_table(cfg_dir / "aliases.txt"))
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
        flag_shared_content(channels, results)
        checked, alive = len(results), sum(1 for r in results.values() if r.ok)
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
    epg_stats = None if args.no_epg else update_epg(
        final, rules, settings, out_dir, state_path.parent / "epg.json", now, generated, args.force_epg)
    write_report(out_dir / "report.md", generated=generated, source_stats=source_stats,
                 channels=final, counts=counts, checked=checked, alive=alive,
                 checking=not args.no_check, epg=epg_stats)
    print(f"[export] {counts}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
