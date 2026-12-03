const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const { mediaResponse } = require("../desktop/media.cjs");

test("просмотр исходника и клипа отдают точные байты при перемотке", async () => {
  const sample = path.resolve(__dirname, "../samples/jump.mp4");
  const bytes = await fs.readFile(sample);
  const key = "1".repeat(32),
    revision = "2".repeat(32);
  const urls = [
    ["source", { key }],
    [revision + "/0", { key, revision, index: 0 }],
    ["preview/" + revision, { key, preview: revision }],
  ];
  for (const [asset, expected] of urls) {
    const request = new Request("streamclip://media/" + key + "/" + asset, {
      headers: { Range: "bytes=230-474" },
    });
    const response = await mediaResponse(request, async (input) => {
      assert.deepEqual(input, expected);
      return sample;
    });
    assert.equal(response.status, 206);
    assert.equal(
      response.headers.get("content-range"),
      "bytes 230-474/" + bytes.length,
    );
    assert.deepEqual(
      Buffer.from(await response.arrayBuffer()),
      bytes.subarray(230, 475),
    );
  }
});

test("устаревший клип и диапазон за концом файла получают корректные ответы", async () => {
  const url = "streamclip://media/" + "f".repeat(32) + "/source";
  const sample = path.resolve(__dirname, "../samples/jump.mp4");
  const size = (await fs.stat(sample)).size;
  const head = await mediaResponse(
    new Request(url, { method: "HEAD" }),
    async () => sample,
  );
  assert.equal(head.headers.get("content-length"), String(size));
  assert.equal(head.body, null);
  const invalid = await mediaResponse(
    new Request(url, { headers: { Range: "bytes=" + size + "-" } }),
    async () => sample,
  );
  assert.equal(invalid.status, 416);
  assert.equal(invalid.headers.get("content-range"), "bytes */" + size);
  const missing = await mediaResponse(new Request(url), async () => {
    throw Error("Клип недоступен.");
  });
  assert.equal(missing.status, 404);
});
