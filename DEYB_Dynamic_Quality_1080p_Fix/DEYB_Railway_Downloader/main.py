import os
import re
import shutil
import subprocess
import tempfile
import json
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

app = FastAPI(title="DEYB Authorized Media Download Service", version="1.3.0")

allowed_origins = [x.strip() for x in os.getenv("ALLOWED_ORIGINS", "*").split(",") if x.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=False,
    allow_methods=["GET"],
    allow_headers=["*"],
)

YTDLP = shutil.which("yt-dlp") or "yt-dlp"
MAX_HEIGHTS = {"360": 360, "480": 480, "720": 720, "1080": 1080, "best": 1080}


def validate_youtube_url(value: str) -> str:
    try:
        parsed = urlparse(value)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid video URL")
    host = (parsed.hostname or "").lower()
    allowed_hosts = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "music.youtube.com"}
    if parsed.scheme != "https" or host not in allowed_hosts:
        raise HTTPException(status_code=400, detail="Only HTTPS YouTube URLs are accepted")
    if host == "youtu.be" and not parsed.path.strip("/"):
        raise HTTPException(status_code=400, detail="Missing YouTube video ID")
    if host != "youtu.be" and not (
        parsed.path.startswith("/watch") or parsed.path.startswith("/shorts/") or parsed.path.startswith("/live/")
    ):
        raise HTTPException(status_code=400, detail="Please provide a single YouTube video URL")
    return value


def extract_info(video_url: str) -> dict:
    command = [
        YTDLP, "--no-warnings", "--no-playlist", "--skip-download",
        "--dump-single-json", "--socket-timeout", "25", "--retries", "2",
        "--extractor-retries", "2", video_url,
    ]
    result = subprocess.run(command, capture_output=True, text=True, timeout=180, check=False)
    if result.returncode != 0:
        raw = (result.stderr or result.stdout or "Metadata request failed")[-4000:]
        if "sign in to confirm" in raw.lower() or "not a bot" in raw.lower():
            raise HTTPException(
                status_code=503,
                detail="YouTube is temporarily refusing automated requests from this server. Please try again later.",
            )
        raise HTTPException(status_code=422, detail="Could not inspect this video's available formats.")
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        raise HTTPException(status_code=502, detail="YouTube returned invalid format information.")


def choose_format_ids(info: dict, max_height: int):
    formats = info.get("formats") or []
    video_only = [
        f for f in formats
        if f.get("format_id") and f.get("vcodec") not in (None, "none")
        and f.get("acodec") in (None, "none")
        and isinstance(f.get("height"), (int, float))
        and f["height"] <= max_height
    ]
    progressive = [
        f for f in formats
        if f.get("format_id") and f.get("vcodec") not in (None, "none")
        and f.get("acodec") not in (None, "none")
        and isinstance(f.get("height"), (int, float))
        and f["height"] <= max_height
    ]

    def score(f):
        return (
            int(f.get("height") or 0),
            int(f.get("fps") or 0),
            1 if f.get("ext") == "mp4" else 0,
            float(f.get("tbr") or 0),
        )

    if video_only:
        video = max(video_only, key=score)
        audios = [
            f for f in formats
            if f.get("format_id") and f.get("vcodec") == "none"
            and f.get("acodec") not in (None, "none")
        ]
        if audios:
            audio = max(audios, key=lambda f: (
                1 if f.get("ext") == "m4a" else 0,
                float(f.get("abr") or 0),
                float(f.get("tbr") or 0),
            ))
            return f'{video["format_id"]}+{audio["format_id"]}', int(video["height"])
    if progressive:
        video = max(progressive, key=score)
        return str(video["format_id"]), int(video["height"])
    raise HTTPException(status_code=422, detail=f"No downloadable format is available at or below {max_height}p.")


@app.get("/")
def health():
    return {"service": "DEYB downloader", "status": "ok", "version": "1.3.0"}


@app.get("/formats")
def available_formats(url: str = Query(..., min_length=12, max_length=2048)):
    video_url = validate_youtube_url(url)
    info = extract_info(video_url)
    heights = set()
    for f in info.get("formats") or []:
        height = f.get("height")
        if (
            isinstance(height, (int, float))
            and f.get("vcodec") not in (None, "none")
            and height <= 1080
        ):
            heights.add(int(height))
    qualities = [{"height": h} for h in sorted(heights) if h in {144, 240, 360, 480, 540, 576, 720, 1080}]
    # Include exact available heights, not guessed presets. Keep ascending for easy selection.
    return {"video_id": info.get("id"), "title": info.get("title"), "qualities": qualities}


@app.get("/download")
def download_media(
    url: str = Query(..., min_length=12, max_length=2048),
    format: str = Query("video", pattern="^(video|audio)$"),
    quality: str = Query("1080", pattern="^(144|240|360|480|540|576|720|1080|best)$"),
):
    video_url = validate_youtube_url(url)
    temp_dir = tempfile.mkdtemp(prefix="deyb-")
    output_template = str(Path(temp_dir) / "%(title).150B-%(id)s.%(ext)s")

    common = [
        YTDLP, "--no-playlist", "--no-warnings", "--no-progress",
        "--restrict-filenames", "--max-filesize", "2G",
        "--match-filter", "duration <= 14400", "--socket-timeout", "25",
        "--retries", "2", "--extractor-retries", "2",
        "--file-access-retries", "2", "-o", output_template,
    ]

    if format == "audio":
        command = common + ["-f", "bestaudio/best", "-x", "--audio-format", "mp3", "--audio-quality", "0", video_url]
    else:
        max_height = MAX_HEIGHTS.get(quality, int(quality) if quality.isdigit() else 1080)
        # Inspect the actual source formats, then explicitly select format IDs.
        # This prevents yt-dlp's fallback selector from silently choosing a higher resolution.
        info = extract_info(video_url)
        selected_format, selected_height = choose_format_ids(info, max_height)
        command = common + [
            "-f", selected_format,
            "--merge-output-format", "mp4",
            video_url,
        ]

    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=1800, check=False)
        if result.returncode != 0:
            raw_error = (result.stderr or result.stdout or "Download failed")[-4000:]
            if "sign in to confirm" in raw_error.lower() or "not a bot" in raw_error.lower():
                raise HTTPException(status_code=503, detail="YouTube is refusing automated requests from this server. Please try again later.")
            raise HTTPException(status_code=422, detail="The requested quality could not be downloaded. Please try another available quality.")
        output_files = [
            f for f in Path(temp_dir).iterdir()
            if f.is_file() and f.suffix.lower() in (".mp4", ".mkv", ".webm", ".mp3", ".m4a", ".opus")
        ]
        if not output_files:
            raise HTTPException(status_code=422, detail="The media file could not be created.")
        media_file = max(output_files, key=lambda f: f.stat().st_size)
        ext = ".mp3" if format == "audio" else media_file.suffix
        safe_name = re.sub(r"[^\w .()\-]+", "_", media_file.stem).strip(" .")[:120] or "youtube-media"
        return FileResponse(
            path=str(media_file),
            filename=safe_name + ext,
            media_type="audio/mpeg" if format == "audio" else "video/mp4",
            background=BackgroundTask(shutil.rmtree, temp_dir, ignore_errors=True),
            headers={"Cache-Control": "no-store"},
        )
    except subprocess.TimeoutExpired:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise HTTPException(status_code=504, detail="Download timed out. Try a shorter video.")
    except HTTPException:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise HTTPException(status_code=500, detail="An unexpected server error occurred.")
