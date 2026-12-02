import asyncio
from pathlib import Path

import yaml
from aiohttp import web

import shutil
import subprocess

import pytest

from check import Probe, check_all, ffprobe_bytes, is_placeholder_vod, pick_variant, resolution_tier
from export import to_m3u, to_txt
from fetch import parse_m3u, parse_txt
from main import flag_shared_content, select_streams
from normalize import Rules, build_channels, is_playable_url, load_alias_table

ROOT = Path(__file__).resolve().parent.parent
CFG = yaml.safe_load((ROOT / "config" / "channels.yaml").read_text(encoding="utf-8"))

M3U = '''#EXTM3U x-tvg-url="x"
#EXTINF:-1 tvg-id="CCTV1.cn" tvg-logo="http://l/a.png" group-title="央視,頻道",CCTV-1 綜合 (1080p)
http://example.com/cctv1.m3u8
#EXTINF:-1 tvg-language="Cantonese" tvg-country="HK" group-title="News",TVB 翡翠台
https://example.com/jade.m3u8
#EXTINF:-1 tvg-language="English" group-title="News",CNN
https://example.com/cnn.m3u8
#EXTINF:-1 group-title="组播",北京卫视
rtp://239.3.1.1:8000
'''

TXT = '''央视频道,#genre#
CCTV1,http://a.com/1.m3u8#http://b.com/1.m3u8
鳳凰衛視中文台,http://a.com/fh.m3u8
更新时间,#genre#
20250101,http://a.com/time.mp4
'''


def rules():
    return Rules(CFG, ["更新时间"], load_alias_table(ROOT / "config" / "aliases.txt"))


def test_parse_m3u_attrs_and_comma_in_attr():
    es = parse_m3u(M3U, "s")
    assert len(es) == 4
    assert es[0].name == "CCTV-1 綜合 (1080p)"
    assert es[0].group == "央視,頻道"
    assert es[0].tvg_id == "CCTV1.cn"
    assert es[1].language == "Cantonese"


def test_parse_txt_multi_url_and_genre():
    es = parse_txt(TXT, "s")
    assert [e.url for e in es[:2]] == ["http://a.com/1.m3u8", "http://b.com/1.m3u8"]
    assert es[2].group == "央视频道"
    assert es[3].group == "更新时间"


def test_normalize_names():
    r = rules()
    assert r.normalize_name("CCTV-1 綜合 (1080p)") == "CCTV1"
    assert r.normalize_name("CCTV-5+ 体育赛事") == "CCTV5+"
    assert r.normalize_name("CCTV 13 新闻 HD") == "CCTV13"
    assert r.normalize_name("鳳凰衛視中文台") == "凤凰中文"
    assert r.normalize_name("TVB翡翠台 1080P") == "翡翠台"
    assert r.normalize_name("湖南衛視[高清]") == "湖南卫视"
    assert r.normalize_name("RTHK TV 31 (港台电视31)") == "RTHK31"
    assert r.normalize_name("FTV News (民視新聞台)") == "民视新闻台"
    assert r.normalize_name("CCTV-1 (1080p)") == "CCTV1"
    assert r.normalize_name("CTi Variety (中天綜合台) (1080p)") == "中天综合台"
    assert r.normalize_name("HOY 77") == r.normalize_name("HOY TV")
    assert r.normalize_name("翡翠台 (免費)") == "翡翠台"
    assert r.channel_key("三立新闻") == r.channel_key("三立新闻台")


def test_build_channels_filters_and_groups():
    r = rules()
    es = parse_m3u(M3U, "m") + parse_txt(TXT, "t")
    chs = build_channels(es, r, log=lambda *_: None)
    assert "cnn" not in chs                      # 非中文
    assert "北京卫视" not in chs                  # 組播位址被排除
    assert "20250101" not in chs                 # 黑名單分組
    assert chs["cctv1"]["group"] == "央视"
    assert len(chs["cctv1"]["streams"]) == 3     # 不同來源合併
    assert chs["翡翠台"]["group"] == "香港"
    assert r.is_cantonese(chs["翡翠台"])
    assert chs["凤凰中文"]["group"] == "香港"


def test_playable_url():
    assert is_playable_url("https://a.com/x.m3u8")
    assert not is_playable_url("rtp://239.1.1.1:80")
    assert not is_playable_url("http://192.168.1.1/x")
    assert not is_playable_url("javascript://x")


def test_select_streams_health_tolerance():
    chs = {"a": {"streams": [{"url": u, "check": True} for u in ("u1", "u2", "u3")]}}
    health = {"u2": {"fail": 0, "last_ok": 1, "latency": 0.5}}
    results = {"u1": Probe(True, 0.3), "u2": Probe(False, reason="timeout"),
               "u3": Probe(False, reason="timeout")}
    select_streams(chs, results, health, {"fail_threshold": 2}, now=100)
    assert chs["a"]["urls"] == ["u1", "u2"]      # u2 曾經可用，第一次失敗先保留
    select_streams(chs, results, health, {"fail_threshold": 2}, now=200)
    assert chs["a"]["urls"] == ["u1"]            # 連續第二次失敗 → 剔除
    assert health["u1"]["last_ok"] == 200


def test_export_formats():
    chs = [{"name": "CCTV1", "group": "央视", "logo": "", "tvg_id": "", "urls": ["http://a", "http://b"]}]
    m3u = to_m3u(chs, ["http://epg"])
    assert m3u.startswith('#EXTM3U x-tvg-url="http://epg"')
    assert m3u.count('group-title="央视",CCTV1') == 2
    assert to_txt(chs) == "央视,#genre#\nCCTV1,http://a\nCCTV1,http://b\n"


def test_check_all_against_local_server():
    async def run():
        app = web.Application()
        routes = {
            "/master.m3u8": "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nlive/v.m3u8\n",
            "/live/v.m3u8": "#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\nseg1.ts\n",
            "/nosegs.m3u8": "#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\nmissing.ts\n",
            "/fake.m3u8": "<html>error</html>",
            "/loop.m3u8": "#EXTM3U\n#EXT-X-TARGETDURATION:10\n#EXTINF:10,\nlive/seg1.ts\n#EXT-X-ENDLIST\n",
        }
        for path, body in routes.items():
            app.router.add_get(path, lambda req, b=body: web.Response(text=b))
        app.router.add_get("/live/seg1.ts", lambda req: web.Response(body=b"\x47" * 188))
        async def slow(req):
            resp = web.StreamResponse(headers={"Content-Type": "video/x-flv"})
            await resp.prepare(req)
            await resp.write(b"FLV\x01" * 256)
            await asyncio.sleep(8)          # 慢線路：送一點就卡住 → 拿到多少算多少，仍算可用
            return resp
        app.router.add_get("/slow.flv", slow)
        app.router.add_get("/gone.mp4", lambda req: web.Response(body=b"\0" * 64, content_type="video/mp4"))
        app.router.add_get("/stream.flv", lambda req: web.Response(body=b"FLV\x01",
                                                                  content_type="video/x-flv"))
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        urls = [f"{base}{p}" for p in ("/master.m3u8", "/nosegs.m3u8", "/fake.m3u8",
                                       "/stream.flv", "/404.m3u8", "/loop.m3u8", "/gone.mp4", "/slow.flv")]
        res = await check_all(urls, timeout=3, concurrency=4, log=lambda *_: None)
        await runner.cleanup()
        return {u.rsplit("/", 1)[1]: r.ok for u, r in res.items()}

    ok = asyncio.run(run())
    assert ok == {"master.m3u8": True, "nosegs.m3u8": False, "fake.m3u8": False,
                  "stream.flv": True, "404.m3u8": False, "loop.m3u8": False, "gone.mp4": False, "slow.flv": True}


def test_name_variants_merge():
    r = rules()
    for a, b in [("TVBS Asia", "TVBS-Asia"), ("TVBS-Asia", "TVBS亚洲"), ("无线新闻", "TVB News"),
                 ("CGTN Documentary", "CGTN记录"), ("福建海峡卫视", "海峡卫视"), ("BRTV 北京卫视", "北京卫视")]:
        assert r.normalize_name(a) == r.normalize_name(b), (a, b)


def test_m3u_single_source_per_channel():
    chs = [{"name": "CCTV1", "group": "央视", "logo": "", "tvg_id": "", "urls": ["http://a", "http://b"]}]
    m3u = to_m3u(chs, None, 1)
    assert m3u.count("#EXTINF") == 1 and "http://b" not in m3u
    assert 'tvg-id="CCTV1"' in m3u


def test_build_epg_matches_by_normalized_name(tmp_path):
    import gzip
    from datetime import datetime, timezone
    from epg import build_epg
    xml = """<?xml version="1.0" encoding="UTF-8"?><tv>
<channel id="477"><display-name>鳳凰衛視中文台</display-name></channel>
<channel id="1"><display-name>CCTV-1 综合</display-name></channel>
<channel id="9"><display-name>不在清单</display-name></channel>
<programme channel="477" start="20261203080000 +0800" stop="20261203090000 +0800"><title>新闻</title></programme>
<programme channel="477" start="20261120080000 +0800" stop="20261120090000 +0800"><title>太旧</title></programme>
<programme channel="1" start="20261203080000 +0800" stop="20261203090000 +0800"><title>朝闻天下</title></programme>
<programme channel="9" start="20261203080000 +0800" stop="20261203090000 +0800"><title>x</title></programme>
</tv>"""
    src = tmp_path / "e.xml"
    src.write_text(xml, encoding="utf-8")
    data, stats = build_epg(["凤凰中文", "CCTV1", "湖南卫视"], [src.as_uri()], rules(),
                            log=lambda *_: None, now=datetime(2026, 12, 3, tzinfo=timezone.utc))
    out = gzip.decompress(data).decode()
    assert stats["matched"] == 2
    assert '<channel id="凤凰中文">' in out and 'channel="CCTV1"' in out
    assert "新闻" in out and "太旧" not in out and "不在清单" not in out


def test_select_streams_prefers_resolution_then_speed():
    chs = {"a": {"streams": [{"url": u, "check": True} for u in ("sd", "hd_slow", "hd_fast", "fhd")]}}
    results = {"sd": Probe(True, 0.1, height=576), "hd_slow": Probe(True, 2.0, height=720),
               "hd_fast": Probe(True, 0.5, height=720), "fhd": Probe(True, 1.0, height=1080)}
    select_streams(chs, results, {}, {"max_sources_per_channel": 3}, now=1)
    assert chs["a"]["urls"] == ["fhd", "hd_fast", "hd_slow"]   # single 版只留第一條 → 最高清
    assert chs["a"]["quality"] == 1080
    # 同級清晰度（1088 視為 1080）比速度
    results["hd_fast"] = Probe(True, 0.2, height=1088)
    select_streams(chs, results, {}, {"max_sources_per_channel": 1}, now=1)
    assert chs["a"]["urls"] == ["hd_fast"]


def test_select_streams_min_height_is_soft():
    chs = {"a": {"streams": [{"url": u, "check": True} for u in ("sd", "hd")]},
           "b": {"streams": [{"url": "sd2", "check": True}]}}
    results = {"sd": Probe(True, 0.1, height=576), "hd": Probe(True, 1, height=720),
               "sd2": Probe(True, 0.1, height=480)}
    select_streams(chs, results, {}, {"min_height": 720}, now=1)
    assert chs["a"]["urls"] == ["hd"]       # 有 720p 就丟掉標清備用
    assert chs["b"]["urls"] == ["sd2"]      # 只有標清的頻道照樣保留


def test_shared_placeholder_content_dropped():
    chs = {k: {"streams": [{"url": k, "check": True}]} for k in ("a", "b", "c", "d")}
    results = {k: Probe(True, 0.1, fingerprint="same") for k in ("a", "b", "c")}
    results["d"] = Probe(True, 0.1, fingerprint="unique")
    health = {"a": {"fail": 0, "last_ok": 1}}
    assert flag_shared_content(chs, results, log=lambda *_: None) == 3
    select_streams(chs, results, health, {}, now=2)
    assert chs["a"]["urls"] == []           # 佔位影片不適用「失敗兩次才剔除」
    assert chs["d"]["urls"] == ["d"]


def test_pick_variant_and_placeholder_vod():
    master = ("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360\nlow.m3u8\n"
              "#EXT-X-STREAM-INF:BANDWIDTH=5000000,RESOLUTION=1920x1080,FRAME-RATE=50\nhigh.m3u8\n"
              "#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=1280x720\nmid.m3u8\n")
    assert pick_variant(master) == ("high.m3u8", 1920, 1080, 50.0)
    assert is_placeholder_vod("#EXTM3U\n#EXTINF:10,\na.ts\n#EXTINF:10,\nb.ts\n#EXT-X-ENDLIST")
    assert not is_placeholder_vod("#EXTM3U\n#EXTINF:10,\na.ts\n")
    assert resolution_tier(1088) == 1080 and resolution_tier(0) == 0 and resolution_tier(544) == 576


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="no ffmpeg")
def test_ffprobe_reads_resolution_from_partial_segment():
    ts = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=25",
                         "-t", "1", "-c:v", "libx264", "-preset", "ultrafast", "-f", "mpegts", "pipe:1"],
                        capture_output=True, check=True).stdout
    assert asyncio.run(ffprobe_bytes(ts[: len(ts) // 2]))[:2] == (1280, 720)


def test_alias_table_and_local_variants():
    r = rules()
    for a, b in [("CCTV-4K (1080p)", "CCTV4K"), ("CCTV-8K (1080p)", "CCTV8K"), ("凤凰卫视台", "凤凰中文"),
                 ("Taiwan Plus TV", "TaiwanPlus"), ("TaiwanPlus Ⓨ", "TaiwanPlus"), ("Anhui TV (1080p)", "安徽卫视"),
                 ("民視無線台", "民视"), ("Celestial Movies (576i)", "天映频道"), ("翡翠台 backup", "翡翠台"),
                 ("東森財經", "东森财经新闻台")]:
        assert r.normalize_name(a) == r.normalize_name(b) == r.normalize_name(r.normalize_name(b)), (a, b)
    assert r.normalize_name("CCTV-4K (1080p)") != "CCTV"
    for a, b in [("东丰综合", "东丰"), ("孟州电视台", "孟州综合"), ("上海新闻", "上海新闻综合"),
                 ("涟水电视台综合", "涟水综合")]:
        assert r.channel_key(a) == r.channel_key(b), (a, b)
    assert r.channel_key("湖南卫视") != r.channel_key("湖南电视台")
