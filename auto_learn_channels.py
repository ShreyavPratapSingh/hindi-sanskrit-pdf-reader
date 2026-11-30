import json
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

CHANNELS = [
    "https://www.youtube.com/@bhajanmarg/videos",
    "https://www.youtube.com/@shrihitradhakripa/videos",
    "https://www.youtube.com/@sadhanpath/videos",
    "https://www.youtube.com/@gurukripahikevalam/videos",
    "https://www.youtube.com/@vrindavanrasmahima/videos",
]

DICT_FILE = Path("pronunciation_dict.json")
STATE_FILE = Path("processed_videos.json")
LOG_FILE = Path("learned_sessions_log.txt")

MAX_TRANSCRIPTS_PER_CHANNEL_PER_RUN = 60
DEVANAGARI_WORD_RE = re.compile(r"[\u0900-\u097F]{3,}")


def load_json(path: Path, default):
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return default
    return default


def expand_visarga(word: str) -> str:
    if "ः" not in word:
        return word
    out = []
    for i, ch in enumerate(word):
        if ch == "ः":
            prev = word[i - 1] if i > 0 else ""
            if prev in ("ि", "ी"):
                out.append("हि")
            elif prev in ("ु", "ू"):
                out.append("हु")
            elif prev in ("े", "ै"):
                out.append("हे")
            elif prev in ("ो", "ौ"):
                out.append("हो")
            else:
                out.append("ह")
        else:
            out.append(ch)
    return "".join(out)


def generate_phonetic_form(word: str) -> str:
    spoken = word
    spoken = spoken.replace("ऽ", " अ")
    spoken = expand_visarga(spoken)
    spoken = spoken.replace("ऋ", "रि").replace("ृ", "्रि")

    replacements = (
        ("ञ्च", "ंच"), ("ञ्ज", "ंज"), ("ण्ड", "ंड"),
        ("ण्ट", "ंट"), ("ण्ठ", "ंठ"), ("न्द", "ंद"),
        ("न्त", "ंत"), ("न्ध", "ंध"), ("ङ्क", "ंक"),
        ("ङ्ग", "ंग"), ("ङ्घ", "ंघ"), ("म्त", "ंत"),
        ("त्त्व", "त्व"), ("ह्ल", "हल"),
    )
    for old, new in replacements:
        spoken = spoken.replace(old, new)

    if spoken.endswith("्") and len(spoken) >= 3:
        spoken = spoken[:-1]

    return spoken.strip()


def fetch_all_channel_videos(channel_url: str) -> list[dict]:
    cmd = [
        "yt-dlp",
        "--flat-playlist",
        "--dump-json",
        "--no-warnings",
        channel_url,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if proc.returncode != 0:
        return []
    videos = []
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
            vid = item.get("id", "").strip()
            if vid:
                videos.append({
                    "id": vid,
                    "title": item.get("title", "") or "",
                    "description": item.get("description", "") or "",
                })
        except Exception:
            pass
    return videos


def fetch_transcript_text(video_id: str, tmpdir: Path) -> str:
    try:
        from youtube_transcript_api import YouTubeTranscriptApi
        if hasattr(YouTubeTranscriptApi, "get_transcript"):
            entries = YouTubeTranscriptApi.get_transcript(video_id, languages=["hi", "sa", "hi-IN"])
            return " ".join(e.get("text", "") for e in entries)
        else:
            api = YouTubeTranscriptApi()
            fetched = api.fetch(video_id, languages=["hi", "sa", "hi-IN"])
            return " ".join(getattr(snippet, "text", "") for snippet in fetched)
    except Exception:
        pass

    try:
        url = f"https://www.youtube.com/watch?v={video_id}"
        out_tpl = str(tmpdir / f"{video_id}.%(ext)s")
        proc = subprocess.run(
            [
                "yt-dlp",
                "--skip-download",
                "--write-subs",
                "--write-auto-subs",
                "--sub-langs", "hi,sa,hi-IN",
                "--sub-format", "vtt/ttml/best",
                "--no-warnings",
                "-o", out_tpl,
                url,
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if proc.returncode == 0:
            chunks = []
            for p in tmpdir.glob(f"{video_id}*"):
                text = p.read_text(encoding="utf-8", errors="ignore")
                chunks.append(re.sub(r"<[^>]+>", " ", text))
            return " ".join(chunks)
    except Exception:
        pass

    return ""


def learn_from_text(text: str, current_dict: dict[str, str]) -> int:
    added = 0
    for word in set(DEVANAGARI_WORD_RE.findall(text)):
        if word in current_dict:
            continue
        spoken = generate_phonetic_form(word)
        if spoken != word and len(spoken) >= 2:
            current_dict[word] = spoken
            added += 1
    return added


def main():
    current_dict: dict[str, str] = load_json(DICT_FILE, {})
    processed_ids: list[str] = load_json(STATE_FILE, [])
    processed_set = set(processed_ids)

    total_new_rules = 0
    total_titles_scanned = 0
    total_transcripts_ok = 0
    channel_notes = []

    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        for ch_url in CHANNELS:
            ch_name = ch_url.split("@")[-1].split("/")[0]
            try:
                all_videos = fetch_all_channel_videos(ch_url)
                if not all_videos:
                    channel_notes.append(f"@{ch_name}: could not list videos")
                    continue

                ch_added = 0
                for v in all_videos:
                    meta_text = f"{v['title']} {v['description']}"
                    ch_added += learn_from_text(meta_text, current_dict)
                total_titles_scanned += len(all_videos)

                unprocessed = [v for v in all_videos if v["id"] not in processed_set]
                batch = unprocessed[:MAX_TRANSCRIPTS_PER_CHANNEL_PER_RUN]
                transcripts_ok = 0
                consecutive_failures = 0

                for v in batch:
                    vid = v["id"]
                    transcript = fetch_transcript_text(vid, tmpdir)
                    if transcript.strip():
                        ch_added += learn_from_text(transcript, current_dict)
                        processed_set.add(vid)
                        processed_ids.append(vid)
                        transcripts_ok += 1
                        consecutive_failures = 0
                    else:
                        consecutive_failures += 1
                        if consecutive_failures >= 5:
                            break

                total_transcripts_ok += transcripts_ok
                total_new_rules += ch_added
                remaining = len(all_videos) - len([v for v in all_videos if v["id"] in processed_set])
                channel_notes.append(
                    f"@{ch_name}: {len(all_videos)} total videos, {transcripts_ok} captions ok, "
                    f"{remaining} captions left, +{ch_added} rules"
                )
            except Exception as exc:
                channel_notes.append(f"@{ch_name}: error ({exc})")

    DICT_FILE.write_text(
        json.dumps(current_dict, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    STATE_FILE.write_text(
        json.dumps(processed_ids, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    log_entry = (
        f"\n[{stamp}] Full-Channel Run | All Titles: {total_titles_scanned} | "
        f"Captions OK: {total_transcripts_ok} | New rules: +{total_new_rules} | "
        f"Total rules: {len(current_dict)}\n"
        + "\n".join(f"  - {note}" for note in channel_notes)
        + "\n"
    )
    prev_log = LOG_FILE.read_text(encoding="utf-8") if LOG_FILE.exists() else ""
    LOG_FILE.write_text(prev_log + log_entry, encoding="utf-8")
    print(log_entry)


if __name__ == "__main__":
    main()
