import asyncio
from pathlib import Path

import yaml
from aiohttp import web

from check import check_all
from export import to_m3u, to_txt
from fetch import parse_m3u, parse_txt
from main import select_streams
from normalize import Rules, build_channels, is_playable_url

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
    return Rules(CFG, ["更新时间"])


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
    results = {"u1": (True, 0.3, ""), "u2": (False, 0, "timeout"), "u3": (False, 0, "timeout")}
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
        }
        for path, body in routes.items():
            app.router.add_get(path, lambda req, b=body: web.Response(text=b))
        app.router.add_get("/live/seg1.ts", lambda req: web.Response(body=b"\x47" * 188))
        app.router.add_get("/stream.flv", lambda req: web.Response(body=b"FLV\x01",
                                                                  content_type="video/x-flv"))
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        urls = [f"{base}{p}" for p in ("/master.m3u8", "/nosegs.m3u8", "/fake.m3u8",
                                       "/stream.flv", "/404.m3u8")]
        res = await check_all(urls, timeout=3, concurrency=4, log=lambda *_: None)
        await runner.cleanup()
        return {u.rsplit("/", 1)[1]: r[0] for u, r in res.items()}

    ok = asyncio.run(run())
    assert ok == {"master.m3u8": True, "nosegs.m3u8": False, "fake.m3u8": False,
                  "stream.flv": True, "404.m3u8": False}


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
