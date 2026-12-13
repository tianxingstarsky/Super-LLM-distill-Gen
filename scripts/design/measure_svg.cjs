"use strict";
const fs = require("node:fs");
const { parseArgs } = require("node:util");
const { renderCanvas, digest, pixelChanged } = require("./inspect_svg.cjs");

// Preserve inherited paint and transforms. Reject nested pairs: omitting the
// parent would remove both layers and confound the contribution measurement.
function layer(root, id) {
  const hits = [];
  function visit(node, parents) {
    if (typeof node === "string") return;
    if (node.attributes.id === id) hits.push({ node, parents });
    const path = [...parents, node];
    for (const child of node.children) visit(child, path);
  }
  visit(root, []);
  if (hits.length !== 1) throw new Error("Expected exactly one element with id " + id);
  const { node, parents } = hits[0];
  if (!parents.length || parents.some(n => !["svg", "g"].includes(n.name))) {
    throw new Error("Select a whole graphic element or group");
  }
  const isolated = parents.reduceRight((child, parent) => ({ ...parent, children: [child] }), node);
  return { node, parents, isolated };
}

async function projection(canvas, selected, prefix, metrics) {
  const { full, width, height, root, raster } = canvas;
  const mask = await raster(selected.isolated, undefined, true);
  const without = await raster(root, selected.node);
  let left = width, top = height, right = 0, bottom = 0, pixels = 0, changed = 0;
  for (let i = 0; i < full.length; i += 4) {
    if (mask[i + 3] < 128) continue;
    const x = i / 4 % width, y = Math.floor(i / 4 / width);
    left = Math.min(left, x);
    top = Math.min(top, y);
    right = Math.max(right, x + 1);
    bottom = Math.max(bottom, y + 1);
    pixels++;
    if (pixelChanged(full, without, i)) changed++;
  }
  if (!pixels) throw new Error("No measurable coverage on canvas for " + prefix);
  for (const [key, value] of Object.entries({ left, top, right, bottom, pixels, changed_pixels: changed })) {
    metrics[prefix + "_" + key] = value;
  }
  return mask;
}

async function measure(source, bodyId, detailId) {
  if (!bodyId || !detailId || bodyId === detailId) throw new Error("Expected two distinct layer IDs");
  const canvas = await renderCanvas(source);
  const body = layer(canvas.root, bodyId), detail = layer(canvas.root, detailId);
  if (body.parents.includes(detail.node) || detail.parents.includes(body.node)) {
    throw new Error("Cannot compare nested layers");
  }
  const metrics = { width: canvas.width, height: canvas.height };
  const a = await projection(canvas, body, "body", metrics);
  const b = await projection(canvas, detail, "detail", metrics);
  let overlap = 0;
  for (let i = 3; i < a.length; i += 4) {
    if (a[i] >= 128 && b[i] >= 128) overlap++;
  }
  metrics.overlap_pixels = overlap;
  metrics.detail_outside_pixels = metrics.detail_pixels - overlap;
  metrics.detail_outside_ratio = metrics.detail_outside_pixels / metrics.detail_pixels;
  return {
    artifact_sha256: digest(source), image_hashes: [digest(await canvas.encode(canvas.full))],
    method: "svg-projection-v1 opaque-alpha>=128 removal-delta>1 " + JSON.stringify({ body: bodyId, detail: detailId }),
    metrics,
  };
}

async function main() {
  const { values } = parseArgs({ options: Object.fromEntries(
    ["input", "body", "detail", "output"].map(key => [key, { type: "string" }])) });
  if (!values.input) throw new Error("Expected --input SVG --body ID --detail ID");
  const source = fs.readFileSync(values.input, "utf8");
  const json = JSON.stringify(await measure(source, values.body, values.detail), null, 2);
  if (values.output) fs.writeFileSync(values.output, json, { flag: "wx" });
  console.log(json);
}

module.exports = { measure };
if (require.main === module) main().catch(error => { console.error(error.message); process.exitCode = 1; });
