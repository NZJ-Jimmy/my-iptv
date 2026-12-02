"""並發測活：確認串流網址真的有內容，並量測解析度、幀率與下載速度。

每條線路會：
1. 一路抓到第一個影片分片（m3u8 會先選解析度最高的子清單），下載前 SAMPLE_BYTES 位元組；
2. 用 ffprobe 分析這段樣本，取得實際解析度與幀率（沒裝 ffprobe 時退回用 m3u8 宣告的 RESOLUTION）；
3. 判斷是不是「無訊號 / 已失效」之類的佔位影片（很短的點播清單、靜態 mp4）。
跨頻道的重複內容（同一段影片被當成很多頻道）由 main.flag_shared_content 處理。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import time
from dataclasses import dataclass, field
from urllib.parse import urljoin

import aiohttp

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/120.0 Mobile Safari/537.36",
    "Accept": "*/*",
}
PLAYLIST_LIMIT = 256 * 1024
SAMPLE_BYTES = 384 * 1024          # 分片樣本大小：夠 ffprobe 讀到 SPS 和幾個畫格，各線路下載量一致才好比速度
SAMPLE_SECONDS = 4.0               # 下載樣本最多花幾秒；慢的線路拿到多少算多少，不會因此判定失效
PLACEHOLDER_VOD_SECONDS = 600      # 帶 #EXT-X-ENDLIST 且總長低於這個秒數 → 視為佔位影片
FFPROBE = shutil.which("ffprobe")
# 這些原因代表「內容本身是假的」，不適用連續失敗才剔除的寬限
PLACEHOLDER_REASONS = {"placeholder vod", "static mp4", "shared placeholder"}

STREAM_INF_RE = re.compile(r"#EXT-X-STREAM-INF:(.*)")
RES_RE = re.compile(r"RESOLUTION=(\d+)x(\d+)", re.I)
BW_RE = re.compile(r"(?<![-\w])BANDWIDTH=(\d+)", re.I)
FPS_RE = re.compile(r"FRAME-RATE=([\d.]+)", re.I)
EXTINF_RE = re.compile(r"#EXTINF:\s*([\d.]+)")
MAP_RE = re.compile(r'#EXT-X-MAP:.*?URI="([^"]+)"')


@dataclass
class Probe:
    ok: bool
    latency: float = 0.0        # 從請求到樣本下載完的秒數（越小越快）
    reason: str = ""
    width: int = 0
    height: int = 0             # 0 = 未知
    fps: float = 0.0
    speed: float = 0.0          # 樣本下載速度 KB/s
    fingerprint: str = ""       # 樣本內容雜湊，用來找「很多頻道其實是同一段佔位影片」
    sample: bytes = field(default=b"", repr=False)   # 給 ffprobe 用，分析完就清掉

    def as_tuple(self):
        return self.ok, self.latency, self.reason


def resolution_tier(height: int) -> int:
    """把高度歸到常見檔位，1088 和 1080 視為同一級。"""
    for tier in (2160, 1440, 1080, 720, 576, 480, 360):
        if height >= tier * 0.9:
            return tier
    return 0 if height <= 0 else 240


def _looks_like_playlist(url: str, ctype: str, body: bytes) -> bool:
    return (b"#EXTM3U" in body[:1024] or "mpegurl" in ctype.lower()
            or url.split("?")[0].lower().endswith(".m3u8"))


def _uris(text: str) -> list[str]:
    return [l.strip() for l in text.splitlines() if l.strip() and not l.strip().startswith("#")]


def pick_variant(text: str) -> tuple[str | None, int, int, float]:
    """master playlist → (解析度最高的子清單 URI, 宣告寬, 宣告高, 宣告幀率)。"""
    lines = [l.strip() for l in text.splitlines()]
    best = None
    for i, line in enumerate(lines):
        m = STREAM_INF_RE.match(line)
        if not m:
            continue
        uri = next((l for l in lines[i + 1:] if l and not l.startswith("#")), None)
        if not uri:
            continue
        attrs = m.group(1)
        r = RES_RE.search(attrs)
        w, h = (int(r.group(1)), int(r.group(2))) if r else (0, 0)
        bw = int(BW_RE.search(attrs).group(1)) if BW_RE.search(attrs) else 0
        f = FPS_RE.search(attrs)
        fps = float(f.group(1)) if f else 0.0
        key = (h, bw)
        if best is None or key > best[0]:
            best = (key, uri, w, h, fps)
    if best is None:
        uris = _uris(text)
        return (uris[0] if uris else None), 0, 0, 0.0
    return best[1], best[2], best[3], best[4]


def is_placeholder_vod(text: str) -> bool:
    """點播清單（有 ENDLIST）而且很短 → 多半是「頻道已失效」之類的循環提示影片。"""
    if "#EXT-X-ENDLIST" not in text:
        return False
    total = sum(float(x) for x in EXTINF_RE.findall(text))
    return total < PLACEHOLDER_VOD_SECONDS


async def _read_upto(resp: aiohttp.ClientResponse, limit: int, budget: float | None = None) -> bytes:
    chunks, size = [], 0
    deadline = time.monotonic() + budget if budget else None
    while size < limit:
        if deadline is None:
            chunk = await resp.content.read(min(65536, limit - size))
        else:
            left = deadline - time.monotonic()
            if left <= 0 and chunks:
                break
            try:
                chunk = await asyncio.wait_for(resp.content.read(min(65536, limit - size)),
                                               max(left, 0) if chunks else None)
            except asyncio.TimeoutError:
                break
        if not chunk:
            break
        chunks.append(chunk)
        size += len(chunk)
    return b"".join(chunks)


async def _get(session: aiohttp.ClientSession, url: str, limit: int = PLAYLIST_LIMIT,
               budget: float | None = None):
    async with session.get(url, headers=HEADERS, allow_redirects=True) as resp:
        if resp.status >= 400:
            return resp.status, "", b"", str(resp.url)
        body = await _read_upto(resp, limit, budget)
        return resp.status, resp.headers.get("Content-Type", ""), body, str(resp.url)


async def ffprobe_bytes(data: bytes, timeout: float = 10) -> tuple[int, int, float] | None:
    """用 ffprobe 分析一段串流樣本 → (寬, 高, 幀率)；沒有影像軌回傳 (0, 0, 0)，失敗回傳 None。"""
    if not FFPROBE or not data:
        return None
    proc = await asyncio.create_subprocess_exec(
        FFPROBE, "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height,avg_frame_rate,r_frame_rate",
        "-of", "json", "-i", "pipe:0",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(data), timeout)
    except (asyncio.TimeoutError, BrokenPipeError, ConnectionResetError):
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        await proc.wait()
        return None
    try:
        streams = json.loads(out or b"{}").get("streams") or []
    except ValueError:
        return None
    if not streams:
        return 0, 0, 0.0
    s = streams[0]
    fps = 0.0
    for key in ("avg_frame_rate", "r_frame_rate"):
        num, _, den = (s.get(key) or "0/0").partition("/")
        try:
            if float(den or 0) > 0:
                fps = float(num) / float(den)
                break
        except ValueError:
            pass
    return int(s.get("width") or 0), int(s.get("height") or 0), round(fps, 2)


async def check_url(session: aiohttp.ClientSession, url: str) -> Probe:
    start = time.monotonic()
    try:
        status, ctype, body, final = await _get(session, url, SAMPLE_BYTES, SAMPLE_SECONDS)
        if status >= 400:
            return Probe(False, reason=f"HTTP {status}")
        if not body:
            return Probe(False, reason="empty")
        dw = dh = 0
        dfps = 0.0
        if _looks_like_playlist(url, ctype, body):
            text = body.decode("utf-8", errors="replace")
            if "#EXTM3U" not in text:
                # 宣稱是 m3u8 卻不是播放清單（常見於失效源回傳 HTML）
                return Probe(False, reason="not m3u8")
            # master playlist → 選解析度最高的子清單往下抓
            for _ in range(2):
                if "#EXT-X-STREAM-INF" not in text:
                    break
                child, w, h, f = pick_variant(text)
                if not child:
                    return Probe(False, reason="empty master")
                dw, dh, dfps = (w, h, f) if h else (dw, dh, dfps)
                final = urljoin(final, child)
                status, ctype, body, final = await _get(session, final)
                if status >= 400 or not body:
                    return Probe(False, reason=f"variant HTTP {status}")
                text = body.decode("utf-8", errors="replace")
            if "#EXTINF" not in text and "#EXT-X-TARGETDURATION" not in text:
                return Probe(False, reason="no segments")
            if is_placeholder_vod(text):
                return Probe(False, reason="placeholder vod")
            segs = _uris(text)
            if not segs:
                return Probe(False, reason="no segments")
            init = b""
            m = MAP_RE.search(text)
            if m:  # fMP4：要先有 init 分片 ffprobe 才看得懂
                _, _, init, _ = await _get(session, urljoin(final, m.group(1)), 64 * 1024)
            seg_start = time.monotonic()
            status, _, sample, _ = await _get(session, urljoin(final, segs[0]), SAMPLE_BYTES, SAMPLE_SECONDS)
            if status >= 400 or not sample:
                return Probe(False, reason=f"segment HTTP {status}")
            seg_time = time.monotonic() - seg_start
            data = init + sample
        else:
            if ctype.startswith("text/html"):
                return Probe(False, reason="html page")
            path = url.split("?")[0].lower()
            if path.endswith(".mp4") or ctype.startswith("video/mp4"):
                return Probe(False, reason="static mp4")   # 直播不會是單一 mp4 檔，多半是提示影片
            sample, data = body, body
            seg_time = time.monotonic() - start
        latency = time.monotonic() - start
        speed = len(sample) / 1024 / max(seg_time, 1e-3)
        return Probe(True, latency=latency, width=dw, height=dh, fps=dfps, speed=round(speed, 1),
                     fingerprint=hashlib.sha1(sample).hexdigest()[:16], sample=data)
    except asyncio.TimeoutError:
        return Probe(False, reason="timeout")
    except Exception as exc:  # noqa: BLE001
        return Probe(False, reason=type(exc).__name__)


async def check_all(urls: list[str], timeout: float = 8, concurrency: int = 128,
                    log=print, probe: bool = True) -> dict[str, Probe]:
    results: dict[str, Probe] = {}
    sem = asyncio.Semaphore(concurrency)
    probe_sem = asyncio.Semaphore(max(2, (os.cpu_count() or 2) * 2)) if probe else None
    if probe and not FFPROBE:
        log("[check] ffprobe not found: resolution only from m3u8 RESOLUTION tags")
    client_timeout = aiohttp.ClientTimeout(total=timeout * 2, sock_connect=timeout, sock_read=timeout)
    connector = aiohttp.TCPConnector(limit=concurrency, ssl=False, ttl_dns_cache=300)
    done = 0

    async with aiohttp.ClientSession(timeout=client_timeout, connector=connector) as session:
        async def worker(u: str):
            nonlocal done
            async with sem:
                try:
                    p = await asyncio.wait_for(check_url(session, u), timeout * 3)
                except asyncio.TimeoutError:
                    p = Probe(False, reason="timeout")
            if p.ok and probe_sem is not None and FFPROBE:
                async with probe_sem:
                    info = await ffprobe_bytes(p.sample)
                if info and info[1]:
                    p.width, p.height, p.fps = info[0], info[1], info[2] or p.fps
            p.sample = b""
            results[u] = p
            done += 1
            if done % 500 == 0:
                log(f"[check] {done}/{len(urls)}")

        await asyncio.gather(*(worker(u) for u in urls))
    ok = [r for r in results.values() if r.ok]
    known = sum(1 for r in ok if r.height)
    log(f"[check] done: {len(ok)}/{len(urls)} alive, resolution known for {known}")
    reasons: dict[str, int] = {}
    for r in results.values():
        if not r.ok:
            key = r.reason.split(" ")[0] if r.reason.startswith("HTTP") else r.reason
            reasons[key] = reasons.get(key, 0) + 1
    log("[check] failures: " + ", ".join(f"{k} {v}" for k, v in sorted(reasons.items(), key=lambda x: -x[1])[:10]))
    return results
