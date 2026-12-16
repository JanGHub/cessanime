"""Offline checks: stream choice (sub/dub, missing episodes, server outage) and that saved data survives. Run: python test_ani_gui.py"""
import base64, json, tempfile
from pathlib import Path
import ani_gui as g

MASTER = """#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="Japanese",LANGUAGE="ja",DEFAULT=YES,URI="aud/a0/index.m3u8"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="English",LANGUAGE="en",DEFAULT=NO,URI="aud/a1/index.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=900000,RESOLUTION=640x360,AUDIO="aud"
360/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=5300000,RESOLUTION=1920x1080,AUDIO="aud"
1080/index.m3u8
"""
MUXED = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1,RESOLUTION=1280x720\n720/index.m3u8\n"
SHOW = {"id": 1, "idMal": 7, "title": {"romaji": "A: B", "english": None}}
CFG = {"src": "https://h/x/master.m3u8?v=1", "edges": {"hosts": [{"base": "https://h"}, {"base": "https://h2"}]},
       "subtitles": [{"src": "https://h/de.vtt", "default": False}, {"src": "https://h/en.vtt", "default": True}]}


def play(dub, master=MASTER, cfg=CFG, down=()):
    def fetch(url, ref=""):
        if url.startswith(g.SITE):
            if not cfg:
                return b'<span class="code">404</span>'
            raw, key = json.dumps(cfg).encode(), b"otaku-embed-v1"
            return b'window.__P="' + base64.b64encode(bytes(c ^ key[i % len(key)] for i, c in enumerate(raw))) + b'"'
        if any(url.startswith(d) for d in down):
            raise OSError("504")
        assert url.endswith("/x/master.m3u8?v=1")
        return master.encode()
    g.fetch = fetch
    return g.stream(SHOW, 1, dub)


def fails(*a, **k):
    try:
        play(*a, **k)
    except RuntimeError as e:
        return str(e)
    raise SystemExit(f"should have failed: {a} {k}")


assert play(False)[-3:] == ["--sub-file=https://h/en.vtt", "--audio-file=https://h/x/aud/a0/index.m3u8", "https://h/x/1080/index.m3u8"]
assert play(True)[-2] == "--audio-file=https://h/x/aud/a1/index.m3u8"
assert play(True, MUXED)[-2:] == ["--sub-file=https://h/en.vtt", "https://h/x/720/index.m3u8"]  # sound inside the video
assert play(True, down=["https://h/"])[-1] == "https://h2/x/1080/index.m3u8"
assert "not answering" in fails(True, down=["https://h"])
assert "dub" in fails(True, MASTER.replace('"en"', '"de"')) and "dub" in fails(True, cfg=None)
assert "not available" in fails(False, cfg=None)
real, g.player_config = g.player_config, lambda mal, ep, dub: dub  # only a dub exists
try:
    g.stream(SHOW, 1, False)
except RuntimeError as e:
    assert "switch to DUB" in str(e)
g.player_config = real
assert "broken link" in fails(False, MASTER.replace("aud/a0/index.m3u8", "file:///C:/x"))

g.DOWNLOADS = Path("D")
cmd, subs, _, name = g.download_args(play(True))
assert name == "A_ B Episode 1" and subs and cmd.count("-i") == 2 and "1:a:0" in cmd and cmd[-1] == str(Path("D/A_ B Episode 1.mp4"))
assert "0:a:0" in g.download_args(play(True, MUXED))[0]

for out in (0, 1, 2, 12, 1180):
    g.player_config = lambda mal, ep, dub: ep <= out
    assert g.latest_real_episode(SHOW) == out

with tempfile.TemporaryDirectory() as d:
    f = Path(d) / "h.json"
    assert g.load_json(f) == {}
    g.save_json(f, {"1": "ü"})
    assert g.load_json(f) == {"1": "ü"}
    for broken in ('{"1": ', "", "[]"):
        f.write_text(broken)
        assert g.load_json(f) == {}
        bad, = Path(d).glob("*.bad")
        assert bad.read_text() == broken  # kept aside, not overwritten
        bad.unlink()
print("ok")
