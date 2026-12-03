const fs = require("node:fs");
const path = require("node:path");
const { Readable } = require("node:stream");

async function mediaResponse(req, resolveAsset) {
  const u = new URL(req.url);
  const m =
    /^\/([0-9a-f]{32})\/(source|([0-9a-f]{32})\/(\d+)|preview\/([a-f0-9]{32}))$/.exec(
      u.pathname,
    );
  if (u.hostname !== "media" || !m || !["GET", "HEAD"].includes(req.method))
    return new Response(null, { status: 404 });
  try {
    const filename = await resolveAsset({
      key: m[1],
      ...(m[3] && { revision: m[3], index: Number(m[4]) }),
      ...(m[5] && { preview: m[5] }),
    });
    const { size } = await fs.promises.stat(filename);
    const mime = {
      ".webm": "video/webm",
      ".mkv": "video/x-matroska",
      ".mov": "video/quicktime",
      ".avi": "video/x-msvideo",
      ".ts": "video/mp2t",
    };
    const headers = {
      "Content-Type": mime[path.extname(filename).toLowerCase()] || "video/mp4",
      "Accept-Ranges": "bytes",
      "Cache-Control": "no-store",
    };
    let start = 0,
      end = size - 1;
    const range = req.headers.get("range");
    if (range) {
      const pair = /^bytes=(\d*)-(\d*)$/.exec(range);
      if (!pair || (!pair[1] && !pair[2]))
        return new Response(null, {
          status: 416,
          headers: { "Content-Range": "bytes */" + size },
        });
      if (!pair[1]) start = Math.max(0, size - Number(pair[2]));
      else {
        start = Number(pair[1]);
        if (pair[2]) end = Math.min(end, Number(pair[2]));
      }
      if (end < start || start >= size)
        return new Response(null, {
          status: 416,
          headers: { "Content-Range": "bytes */" + size },
        });
      headers["Content-Range"] = "bytes " + start + "-" + end + "/" + size;
    }
    headers["Content-Length"] = String(end - start + 1);
    const body =
      req.method === "HEAD"
        ? null
        : Readable.toWeb(
            fs.createReadStream(filename, { start, end, signal: req.signal }),
          );
    return new Response(body, { status: range ? 206 : 200, headers });
  } catch {
    return new Response(null, { status: 404 });
  }
}

module.exports = { mediaResponse };
