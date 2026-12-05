#!/usr/bin/env python3
"""Turn a plain-text news brief script into an MP3 episode and update a podcast RSS feed.

Usage:
  python3 build_episode.py --script brief.txt --site-dir ./site --base-url https://USER.github.io/games-brief \
      [--date 2026-12-04] [--models ./models] [--voice am_michael] [--keep 30]

Produces:
  site/episodes/games-brief-YYYY-MM-DD.mp3
  site/feed.xml          (RSS 2.0 + iTunes tags, newest first, keeps last N episodes)
  site/episodes.json     (episode index used to rebuild the feed)
  site/cover.png         (created once if missing)
"""
import argparse, datetime as dt, email.utils, json, os, re, subprocess, sys, tempfile
from xml.sax.saxutils import escape

SHOW_TITLE = "Darren's Games Brief"
SHOW_DESC = ("A private daily briefing on AI in games, 3D generative AI, studio news, layoffs, "
             "announcements, trailers and cancellations.")
AUTHOR = "Darren Perianen"


def synth(text, models, voice, out_mp3):
    import numpy as np, soundfile as sf
    from kokoro_onnx import Kokoro
    k = Kokoro(os.path.join(models, "kokoro-v1.0.onnx"), os.path.join(models, "voices-v1.0.bin"))
    # Split on blank lines so each paragraph is synthesized separately with a short pause between.
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    chunks, sr = [], 24000
    for p in paras:
        audio, sr = k.create(p.replace("\n", " "), voice=voice, speed=1.05, lang="en-us")
        chunks.append(audio)
        chunks.append(np.zeros(int(sr * 0.6), dtype=audio.dtype))
    wav = np.concatenate(chunks)
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as t:
        sf.write(t.name, wav, sr)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", t.name, "-ac", "1", "-b:a", "64k", out_mp3], check=True)
    os.unlink(t.name)
    return len(wav) / sr


def synth_google(text, voice, out_mp3):
    """Google Cloud Text-to-Speech (Chirp 3 HD) via REST with an API key in GOOGLE_TTS_API_KEY."""
    import base64, urllib.request
    key = os.environ.get("GOOGLE_TTS_API_KEY")
    if not key:
        raise RuntimeError("GOOGLE_TTS_API_KEY not set")
    paras = [p.strip().replace("\n", " ") for p in re.split(r"\n\s*\n", text) if p.strip()]
    # Group paragraphs into chunks well under the per-request limit.
    chunks, cur = [], ""
    for p in paras:
        if cur and len(cur) + len(p) > 1500:
            chunks.append(cur); cur = p
        else:
            cur = (cur + "\n\n" + p) if cur else p
    if cur:
        chunks.append(cur)
    lang = "-".join(voice.split("-")[:2])
    tmpdir = tempfile.mkdtemp()
    parts = []
    for i, c in enumerate(chunks):
        body = json.dumps({"input": {"text": c}, "voice": {"languageCode": lang, "name": voice},
                           "audioConfig": {"audioEncoding": "MP3", "sampleRateHertz": 24000}}).encode()
        req = urllib.request.Request("https://texttospeech.googleapis.com/v1/text:synthesize",
                                     data=body, headers={"Content-Type": "application/json", "X-Goog-Api-Key": key})
        with urllib.request.urlopen(req, timeout=120) as r:
            audio = base64.b64decode(json.load(r)["audioContent"])
        part = os.path.join(tmpdir, f"p{i:03d}.mp3")
        open(part, "wb").write(audio)
        parts.append(part)
    lst = os.path.join(tmpdir, "list.txt")
    # 0.5s of silence between chunks
    sil = os.path.join(tmpdir, "sil.mp3")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono",
                    "-t", "0.5", "-b:a", "64k", sil], check=True)
    with open(lst, "w") as f:
        for part in parts:
            f.write(f"file '{part}'\nfile '{sil}'\n")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lst,
                    "-ac", "1", "-b:a", "64k", out_mp3], check=True)
    dur = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", out_mp3],
                         capture_output=True, text=True, check=True).stdout.strip()
    return float(dur)


def make_cover(path):
    # 1400x1400 plain cover generated with ffmpeg (no external assets).
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=0x1b2340:s=1400x1400",
                    "-vf", "drawtext=text='Games Brief':fontcolor=white:fontsize=150:x=(w-text_w)/2:y=(h-text_h)/2",
                    "-frames:v", "1", path], check=True)


def write_feed(site, base, eps):
    items = []
    for e in eps:
        url = f"{base}/episodes/{e['file']}"
        items.append(f"""    <item>
      <title>{escape(e['title'])}</title>
      <description>{escape(e['summary'])}</description>
      <guid isPermaLink="false">{escape(e['file'])}-{e['bytes']}</guid>
      <pubDate>{e['pubDate']}</pubDate>
      <enclosure url="{escape(url)}" length="{e['bytes']}" type="audio/mpeg"/>
      <itunes:duration>{e['duration']}</itunes:duration>
      <itunes:explicit>false</itunes:explicit>
    </item>""")
    now = email.utils.format_datetime(dt.datetime.now(dt.timezone.utc))
    feed = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
  <channel>
    <title>{escape(SHOW_TITLE)}</title>
    <link>{escape(base)}</link>
    <description>{escape(SHOW_DESC)}</description>
    <language>en-us</language>
    <lastBuildDate>{now}</lastBuildDate>
    <itunes:author>{escape(AUTHOR)}</itunes:author>
    <itunes:image href="{escape(base)}/cover.png"/>
    <itunes:category text="News"/>
    <itunes:explicit>false</itunes:explicit>
    <itunes:block>Yes</itunes:block>
{chr(10).join(items)}
  </channel>
</rss>
"""
    with open(os.path.join(site, "feed.xml"), "w") as f:
        f.write(feed)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--script", required=True)
    ap.add_argument("--site-dir", required=True)
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--date", default=dt.date.today().isoformat())
    ap.add_argument("--models", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "models"))
    ap.add_argument("--engine", choices=["google", "kokoro", "auto"], default="kokoro",
                    help="auto = try Google Chirp 3 HD, fall back to Kokoro")
    ap.add_argument("--voice", default="am_michael", help="Kokoro voice")
    ap.add_argument("--google-voice", default="en-US-Chirp3-HD-Charon")
    ap.add_argument("--summary", default="")
    ap.add_argument("--keep", type=int, default=30)
    a = ap.parse_args()

    site, base = a.site_dir, a.base_url.rstrip("/")
    os.makedirs(os.path.join(site, "episodes"), exist_ok=True)
    if not os.path.exists(os.path.join(site, "cover.png")):
        make_cover(os.path.join(site, "cover.png"))

    text = open(a.script).read()
    fname = f"games-brief-{a.date}.mp3"
    out = os.path.join(site, "episodes", fname)
    engine = a.engine
    if engine in ("google", "auto"):
        try:
            secs = synth_google(text, a.google_voice, out)
            engine = "google"
        except Exception as e:
            if a.engine == "google":
                raise
            print(f"Google TTS failed ({e}); falling back to Kokoro", file=sys.stderr)
            engine = "kokoro"
    if engine == "kokoro":
        secs = synth(text, a.models, a.voice, out)

    idx_path = os.path.join(site, "episodes.json")
    eps = json.load(open(idx_path)) if os.path.exists(idx_path) else []
    eps = [e for e in eps if e["file"] != fname]
    # A date may carry an edition suffix (e.g. 2026-12-04b) for extra episodes
    # on the same day; those get their own file, a labelled title and a "now" pubDate.
    d = dt.date.fromisoformat(a.date[:10])
    edition = a.date[10:].strip("-")
    if edition:
        pub = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        label = " (late edition)"
    else:
        pub = dt.datetime(d.year, d.month, d.day, 11, 0, tzinfo=dt.timezone.utc)  # ~6am ET
        label = ""
    eps.insert(0, {
        "file": fname,
        "title": f"Games Brief — {d.strftime('%A, %B')} {d.day}, {d.year}{label}",
        "summary": a.summary or text[:300].replace("\n", " "),
        "pubDate": email.utils.format_datetime(pub),
        "bytes": os.path.getsize(out),
        "duration": f"{int(secs)//60:02d}:{int(secs)%60:02d}",
    })
    eps.sort(key=lambda e: e["file"], reverse=True)
    for old in eps[a.keep:]:
        p = os.path.join(site, "episodes", old["file"])
        if os.path.exists(p):
            os.remove(p)
    eps = eps[:a.keep]
    json.dump(eps, open(idx_path, "w"), indent=2)
    write_feed(site, base, eps)
    print(json.dumps({"engine": engine, "mp3": out, "seconds": round(secs), "feed": os.path.join(site, "feed.xml")}))


if __name__ == "__main__":
    main()
