// Vercel Serverless Function: /api/playlist
// Configure YOUTUBE_API_KEY in Vercel Project Settings > Environment Variables.

const YOUTUBE_API_BASE = "https://www.googleapis.com/youtube/v3";

function sendJson(res, status, payload) {
  res.status(status).setHeader("Content-Type", "application/json; charset=utf-8");
  res.setHeader("Cache-Control", "no-store");
  return res.end(JSON.stringify(payload));
}

function extractPlaylistId(input) {
  const value = String(input || "").trim();
  if (/^[A-Za-z0-9_-]{10,}$/.test(value) && !value.includes("http")) return value;
  try {
    const parsed = new URL(value);
    return parsed.searchParams.get("list") || "";
  } catch {
    const match = value.match(/[?&]list=([A-Za-z0-9_-]+)/);
    return match ? match[1] : "";
  }
}

function parseDuration(iso) {
  const match = String(iso || "").match(/PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?/);
  return match ? Number(match[1] || 0) * 3600 + Number(match[2] || 0) * 60 + Number(match[3] || 0) : 0;
}

async function youtube(path, params, apiKey) {
  const url = new URL(`${YOUTUBE_API_BASE}/${path}`);
  Object.entries({ ...params, key: apiKey }).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== "") url.searchParams.set(key, String(value));
  });
  const response = await fetch(url);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const message = data?.error?.message || `YouTube API request failed (${response.status})`;
    const error = new Error(message);
    error.status = response.status;
    throw error;
  }
  return data;
}

export default async function handler(req, res) {
  if (req.method !== "GET") return sendJson(res, 405, { error: "Method not allowed. Use GET." });

  const apiKey = process.env.YOUTUBE_API_KEY;
  if (!apiKey) {
    return sendJson(res, 500, {
      error: "YOUTUBE_API_KEY is not configured. Add it in Vercel Environment Variables, then redeploy."
    });
  }

  const rawInput = req.query?.urlOrId || "";
  const playlistId = extractPlaylistId(rawInput);
  if (!playlistId) return sendJson(res, 400, { error: "Invalid YouTube playlist URL or ID." });

  try {
    const meta = await youtube("playlists", { part: "snippet", id: playlistId }, apiKey);
    if (!meta.items?.length) {
      return sendJson(res, 404, { error: "Playlist not found. It may be private, deleted, or unavailable." });
    }
    const snippet = meta.items[0].snippet || {};
    const playlist = {
      id: playlistId,
      title: snippet.title || "",
      channelTitle: snippet.channelTitle || ""
    };

    const items = [];
    let pageToken = "";
    let pageCount = 0;
    do {
      const page = await youtube("playlistItems", {
        part: "snippet,contentDetails",
        playlistId,
        maxResults: 50,
        pageToken
      }, apiKey);

      for (const raw of page.items || []) {
        const sn = raw.snippet || {};
        const id = sn.resourceId?.videoId || raw.contentDetails?.videoId || "";
        // Exclude unavailable placeholders completely. Visible videos receive
        // consecutive positions matching their order in the returned playlist.
        if (!id || sn.title === "Deleted video" || sn.title === "Private video") continue;
        const zeroBasedPosition = items.length;
        const thumbnail = sn.thumbnails?.maxres?.url || sn.thumbnails?.high?.url || sn.thumbnails?.medium?.url || sn.thumbnails?.default?.url || `https://i.ytimg.com/vi/${id}/mqdefault.jpg`;
        items.push({
          id,
          playlistPosition: zeroBasedPosition,
          originalIndex: zeroBasedPosition + 1,
          title: sn.title || "Untitled Video",
          url: `https://www.youtube.com/watch?v=${id}&list=${playlistId}`,
          addedAt: sn.publishedAt || "",
          publishedAt: raw.contentDetails?.videoPublishedAt || sn.publishedAt || "",
          thumbnail,
          channelTitle: sn.videoOwnerChannelTitle || sn.channelTitle || "",
          duration: "",
          durationSeconds: 0
        });
      }

      pageToken = page.nextPageToken || "";
      pageCount += 1;
    } while (pageToken && pageCount < 50);

    if (pageToken) {
      throw new Error("Playlist exceeds the 2,500-item retrieval limit. Results were not returned because the full original order could not be verified.");
    }

    const seenPositions = new Set();
    for (const item of items) {
      if (seenPositions.has(item.originalIndex)) {
        throw new Error(`Duplicate playlist position detected (#${item.originalIndex}). Original order cannot be verified.`);
      }
      seenPositions.add(item.originalIndex);
    }
    items.sort((a, b) => a.originalIndex - b.originalIndex);

    // Retrieve durations in batches of 50 IDs. The playlist itself remains available
    // even if duration lookup fails, so duration is treated as optional metadata.
    for (let i = 0; i < items.length; i += 50) {
      const ids = items.slice(i, i + 50).map(item => item.id).join(",");
      if (!ids) continue;
      try {
        const videoData = await youtube("videos", { part: "contentDetails", id: ids }, apiKey);
        const durationById = new Map((videoData.items || []).map(video => [video.id, video.contentDetails?.duration || ""]));
        for (const item of items.slice(i, i + 50)) {
          item.duration = durationById.get(item.id) || "";
          item.durationSeconds = parseDuration(item.duration);
        }
      } catch (durationError) {
        // Keep the playlist results; the UI can still sort by date and export.
      }
    }

    return sendJson(res, 200, { playlist, items });
  } catch (error) {
    const status = error.status && error.status >= 400 && error.status < 600 ? error.status : 500;
    return sendJson(res, status, { error: error.message || "Unable to fetch this playlist." });
  }
}
