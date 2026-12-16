"""Offline checks: stream choice (sub/dub, missing episodes, server outage) and that saved data survives. Run: python test_ani_gui.py"""
import base64, json, tempfile
from pathlib import Path
from types import SimpleNamespace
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
assert name == "A_ B Episode 1" and subs and cmd.count("-i") == 2 and "1:a:0" in cmd and cmd[-1] == str(Path("D/A_ B Episode 1.part.mp4"))
assert "0:a:0" in g.download_args(play(True, MUXED))[0]
assert list(g.progress(["  Duration: 00:10:00.00, start", "Duration: 00:09:59.00", "[hls] Opening x", "size=1 time=00:01:00.50 bitrate",
                        "time=00:01:01.00", "time=N/A", "time=00:10:00.00"])) == [10, 100]

for out in (0, 1, 2, 12, 1180):
    g.player_config = lambda mal, ep, dub: ep <= out
    assert g.latest_real_episode(SHOW) == out

def lookup(mal, ep, dub):
    if ep == 3:
        raise OSError("offline")
    return ep == 1


g.player_config = lookup
app = SimpleNamespace(dub=True, open_show=SHOW, dubs={(1, n): (0, None) for n in (1, 2, 3)})
g.App._load_dubs(app, SHOW, [1, 2, 3])
assert [g.App._no_dub(app, SHOW, n) for n in (1, 2, 3)] == [False, True, False]  # only a sure "no" greys a row out
assert (1, 3) not in app.dubs  # asked again next time
app.dub = False
assert not g.App._no_dub(app, SHOW, 2)

def show(i, genres, recs, related=()):
    return {"id": i, "title": {"english": f"S{i}", "romaji": ""}, "genres": genres, "relations": {"nodes": [{"id": r, "relations": {"nodes": [{"id": r + 1}]}} for r in related]},
            "recommendations": {"nodes": [{"rating": r, "mediaRecommendation": m} for r, m in recs]}}


def rec(i, genre="Drama", **k):
    return {"id": i, "genres": [genre], "isAdult": False, "status": "FINISHED", "averageScore": 70, "relations": {"edges": []}, **k}


def seen(n, **k):
    return {"watched": list(range(n)), "media": {"episodes": 1000}, **k}


w = g.taste({"1": seen(0), "2": seen(0, hidden=True), "3": seen(12), "4": seen(5), "5": seen(12)}, {"4": True, "5": False})
assert w == {1: 0.3, 3: 1, 4: 2, 5: -1}
shows = [show(3, ["Drama"], [(9, rec(10)), (9, rec(11)), (0, rec(17)), (5, None)]),
         show(4, ["Action"], [(50, rec(12, "Action")), (50, rec(13, isAdult=True)), (50, rec(14, status="NOT_YET_RELEASED")), (50, rec(15)), (50, rec(16)),
                         (50, rec(18, relations={"edges": [{"relationType": "PREQUEL"}]}))], [15]),
         show(5, ["Horror"], [(5, rec(11)), (5, rec(19, "Horror"))])]
items, why = g.rank(shows, w, {3, 4, 5})
assert [m["id"] for m in items] == [12, 10]  # liked first; disliked lookalike, adult, unreleased, other seasons, no votes: out
assert why[12] == ("You liked", "S4") and why[10] == ("You watched", "S3")
assert [m["id"] for m in g.rank(shows, w, {10})[0]] == [12]
assert [m["id"] for m in g.rank(shows, w, set(), "Drama")[0]] == [10]
assert g.recommend({}, set()) == ([], {})

app.hist = {"1": {"ts": 1}, "2": {"ts": 3, "hidden": True}, "3": {"ts": 2}}
assert [h["ts"] for h in g.App._started(app)] == [2, 1]

g.fetch = lambda url: b"1.0.8\n"
for g.VERSION, newer in (("1.0.8", False), ("1.0.7", True)):
    assert g.update_available() == newer
g.VERSION = None  # not the packaged program
with tempfile.TemporaryDirectory() as d:
    mine, g.__file__ = g.__file__, str(Path(d) / "ani_gui.py")
    Path(g.__file__).write_bytes(b"a\r\nb")
    for online, newer in ((b"a\nb", False), (b"a\nc", True)):
        g.fetch = lambda url: online
        assert g.update_available() == newer
    (Path(d) / ".git").mkdir()
    assert not g.update_available()  # never offer to replace unpushed work
    g.__file__ = mine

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
