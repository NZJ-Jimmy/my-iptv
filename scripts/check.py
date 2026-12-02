"""並發測活：確認串流網址真的有內容。"""
from __future__ import annotations

import asyncio
import time
from urllib.parse import urljoin

import aiohttp

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/120.0 Mobile Safari/537.36",
    "Accept": "*/*",
}
READ_LIMIT = 64 * 1024


def _looks_like_playlist(url: str, ctype: str, body: bytes) -> bool:
    return (b"#EXTM3U" in body[:1024] or "mpegurl" in ctype.lower()
            or url.split("?")[0].lower().endswith(".m3u8"))


def _first_uri(text: str) -> str | None:
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            return line
    return None


async def _get(session: aiohttp.ClientSession, url: str, limit: int = READ_LIMIT):
    async with session.get(url, headers=HEADERS, allow_redirects=True) as resp:
        if resp.status >= 400:
            return resp.status, "", b"", str(resp.url)
        body = await resp.content.read(limit)
        return resp.status, resp.headers.get("Content-Type", ""), body, str(resp.url)


async def check_url(session: aiohttp.ClientSession, url: str) -> tuple[bool, float, str]:
    """回傳 (是否可用, 延遲秒數, 失敗原因)。"""
    start = time.monotonic()
    try:
        status, ctype, body, final = await _get(session, url)
        if status >= 400:
            return False, 0, f"HTTP {status}"
        if not body:
            return False, 0, "empty"
        if _looks_like_playlist(url, ctype, body):
            text = body.decode("utf-8", errors="replace")
            if "#EXTM3U" not in text:
                # 宣稱是 m3u8 卻不是播放清單（常見於失效源回傳 HTML）
                return False, 0, "not m3u8"
            # master playlist → 再往下抓一層
            for _ in range(2):
                if "#EXT-X-STREAM-INF" not in text:
                    break
                child = _first_uri(text)
                if not child:
                    return False, 0, "empty master"
                final = urljoin(final, child)
                status, ctype, body, final = await _get(session, final)
                if status >= 400 or not body:
                    return False, 0, f"variant HTTP {status}"
                text = body.decode("utf-8", errors="replace")
            if "#EXTINF" not in text and "#EXT-X-TARGETDURATION" not in text:
                return False, 0, "no segments"
            # 抓第一個分片的前幾 KB，確認分片也能存取
            seg = _first_uri(text)
            if seg:
                status, _, sbody, _ = await _get(session, urljoin(final, seg), 4096)
                if status >= 400 or not sbody:
                    return False, 0, f"segment HTTP {status}"
        elif ctype.startswith("text/html"):
            return False, 0, "html page"
        return True, time.monotonic() - start, ""
    except asyncio.TimeoutError:
        return False, 0, "timeout"
    except Exception as exc:  # noqa: BLE001
        return False, 0, type(exc).__name__


async def check_all(urls: list[str], timeout: float = 8, concurrency: int = 128,
                    log=print) -> dict[str, tuple[bool, float, str]]:
    results: dict[str, tuple[bool, float, str]] = {}
    sem = asyncio.Semaphore(concurrency)
    client_timeout = aiohttp.ClientTimeout(total=timeout * 2, sock_connect=timeout, sock_read=timeout)
    connector = aiohttp.TCPConnector(limit=concurrency, ssl=False, ttl_dns_cache=300)
    done = 0

    async with aiohttp.ClientSession(timeout=client_timeout, connector=connector) as session:
        async def worker(u: str):
            nonlocal done
            async with sem:
                try:
                    results[u] = await asyncio.wait_for(check_url(session, u), timeout * 3)
                except asyncio.TimeoutError:
                    results[u] = (False, 0, "timeout")
            done += 1
            if done % 500 == 0:
                log(f"[check] {done}/{len(urls)}")

        await asyncio.gather(*(worker(u) for u in urls))
    ok = sum(1 for r in results.values() if r[0])
    log(f"[check] done: {ok}/{len(urls)} alive")
    return results
