DEYB Backend 1.3.0 — Dynamic quality detection
================================================

1. Replace the current Railway backend files with main.py, requirements.txt and Dockerfile from this folder.
2. Deploy the service.
3. Confirm the root endpoint returns version 1.3.0.
4. Confirm /formats?url=<single YouTube video URL> returns only actual available video heights.
5. Deploy the updated Vercel frontend after Railway is live.

The frontend now fetches /formats separately when a visitor opens a video's quality menu. Only real available resolutions up to 1080p are shown.
The backend re-inspects the source and selects explicit format IDs at or below the chosen height. It will not silently fall back to a higher resolution.

No visitor Google cookies or login are requested. YouTube may still block cloud IPs; if so the API reports a clear 503.
Use only media you own or are authorized to download.
