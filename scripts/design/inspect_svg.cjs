// Offline proof of a static SVG. Never load the submitted document in a browser.
"use strict";
const { createHash } = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const { parseArgs } = require("node:util");
const { SaxesParser } = require("saxes");
const sharp = require("sharp");

const SVG = "http://www.w3.org/2000/svg";
const elements = new Set("svg g rect circle ellipse polygon polyline line path text tspan title desc".split(" "));
const properties = new Set((
  "id x y x1 x2 y1 y2 cx cy r rx ry width height d points transform " +
  "fill fill-opacity fill-rule stroke stroke-width stroke-linejoin stroke-linecap stroke-miterlimit " +
  "stroke-opacity stroke-dasharray stroke-dashoffset opacity color " +
  "font-family font-size font-weight font-style letter-spacing word-spacing text-anchor dx dy " +
  "dominant-baseline alignment-baseline baseline-shift textLength lengthAdjust xml:space"
).split(" "));
const pixelLength = value => /^\d+(?:\.\d+)?(?:px)?$/.test(value) ? parseFloat(value) : NaN;

function checkSpec(spec) {
  const positive = n => Number.isFinite(n) && n > 0;
  const checks = {
    width: positive, height: positive, minFontSize: positive,
    matchViewBox: value => typeof value === "boolean",
    fontFamily: value => typeof value === "string" && value.trim(),
    texts: value => Array.isArray(value) && value.every(text => typeof text === "string"),
  };
  if (!spec || Array.isArray(spec) || typeof spec !== "object") throw new Error("Expected an object for --spec");
  for (const [key, value] of Object.entries(spec)) {
    if (!Object.hasOwn(checks, key) || !checks[key](value)) throw new Error("Invalid inspection setting: " + key);
  }
}

function parse(source) {
  if (typeof source !== "string" || Buffer.byteLength(source) > 256 * 1024 || !/^\s*<svg[\s>]/.test(source)) {
    throw new Error("Expected one raw SVG up to 256 KiB");
  }
  const parser = new SaxesParser();
  for (const event of ["doctype", "processinginstruction", "cdata"]) {
    parser.on(event, () => { throw new Error("Unsupported XML markup"); });
  }
  const stack = [];
  const texts = [];
  const rectangles = [];
  let root, count = 0;
  parser.on("opentag", ({ name, attributes }) => {
    const parent = stack.at(-1);
    if (++count > 1024 || stack.length >= 24 || !elements.has(name) ||
        (!parent && (root || name !== "svg")) || (parent && name === "svg")) {
      throw new Error("Unsupported element or document complexity");
    }
    for (const [key, value] of Object.entries(attributes)) {
      if (!parent && (key === "viewBox" || key === "xmlns" && value === SVG ||
          key === "version" && ["1.0", "1.1", "2.0"].includes(value))) continue;
      // No events, style sheets, CSS escapes, references, links or embedded resources.
      if (!properties.has(key) || /url\s*\(|[^\p{L}\d\s#%.,()+\-_'"]/iu.test(value)) {
        throw new Error("Unsupported SVG attribute or value: " + key);
      }
    }
    const node = { name, attributes, children: [] };
    if (parent) parent.children.push(node);
    else root = node;
    if (name === "text") {
      const inherited = Object.assign({}, ...stack.map(entry => entry.attributes), attributes);
      // Keep the original transforms and inherited typography when measuring the
      // lettering by itself on transparency. Siblings would contaminate its mask.
      const isolated = stack.reduceRight((child, group) => ({ ...group, children: [child] }), node);
      texts.push({ node, isolated, size: pixelLength(inherited["font-size"]), font: inherited["font-family"] });
      if (texts.length > 48) throw new Error("Too many text runs");
    }
    if (name === "rect") rectangles.push({ ...attributes, groups: stack.map(n => n.attributes.transform).filter(Boolean) });
    stack.push(node);
  });
  parser.on("closetag", () => stack.pop());
  parser.on("text", value => {
    if (stack.length) stack.at(-1).children.push(value);
    else if (value.trim()) throw new Error("Unexpected text outside SVG");
  });
  parser.write(source).close();
  const { width, height, viewBox, xmlns } = root.attributes;
  const w = pixelLength(width), h = pixelLength(height);
  if (xmlns !== SVG || !Number.isInteger(w) || !Number.isInteger(h) ||
      Math.min(w, h) < 1 || Math.max(w, h) > 4096 || w * h > 5000000) {
    throw new Error("Expected SVG namespace and bounded integer pixel dimensions");
  }
  const box = viewBox?.trim().split(/[\s,]+/).map(Number);
  if (box && (box.length !== 4 || !box.every(Number.isFinite) || box[2] <= 0 || box[3] <= 0)) {
    throw new Error("Invalid viewBox");
  }
  return { root, texts, rectangles, width: w, height: h, viewBox: box };
}

// Rebuild XML exclusively from the accepted tree. The optional omission isolates
// the actual contribution of a text element, including any later occlusion.
const escape = value => value.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;");
function serialize(node, omit, opaqueInk = false) {
  if (node === omit) return "";
  if (typeof node === "string") return escape(node);
  const attrs = Object.entries(node.attributes).map(([key, value]) => {
    // A translucent fill can still cover the full width of a stroke. Only the
    // coverage mask ignores opacity. The two measured renders keep all layers.
    if (opaqueInk && (key === "opacity" || key.endsWith("-opacity"))) value = "1";
    if (opaqueInk && /^(fill|stroke|color)$/.test(key) && /^(?:#(?:\w{4}|\w{8})$|rgba|hsla)/i.test(value.trim())) {
      value = "#000";
    }
    return ` ${key}="${escape(value)}"`;
  }).join("");
  return `<${node.name}${attrs}>${node.children.map(n => serialize(n, omit, opaqueInk)).join("")}</${node.name}>`;
}
function content(node) {
  return typeof node === "string" ? node : node.children.map(content).join("");
}
const linear = Array.from({ length: 256 }, (_, channel) => {
  const c = channel / 255;
  return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
});
function luminance(rgba, i) {
  return 0.2126 * linear[rgba[i]] + 0.7152 * linear[rgba[i + 1]] + 0.0722 * linear[rgba[i + 2]];
}
function pixelChanged(full, without, i) {
  return Math.abs(full[i] - without[i]) > 1 || Math.abs(full[i + 1] - without[i + 1]) > 1 ||
    Math.abs(full[i + 2] - without[i + 2]) > 1 || Math.abs(full[i + 3] - without[i + 3]) > 1;
}

function bounds(full, without, mask, coverage, width, height) {
  let x0 = width, y0 = height, x1 = -1, y1 = -1, pixels = 0;
  let corePixels = 0, hiddenCorePixels = 0;
  let sampledPixels = 0, weakPixels = 0, unknownPixels = 0, sum = 0;
  for (let i = 0; i < full.length; i += 4) {
    if (!mask[i + 3]) continue;
    // Blending a glyph over an identical colour can still round a channel by one.
    const changed = pixelChanged(full, without, i);
    if (mask[i + 3] >= 128) {
      corePixels++;
      if (!changed) hiddenCorePixels++;
    }
    if (!changed) continue;
    // Skip antialiased edges and do not assume a white page behind a transparent SVG.
    if (coverage[i + 3] >= 230) {
      if (full[i + 3] !== 255 || without[i + 3] !== 255) {
        unknownPixels++;
      } else {
        const a = luminance(full, i), b = luminance(without, i);
        const ratio = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
        sum += ratio;
        sampledPixels++;
        if (ratio < 2) weakPixels++;
      }
    }
    const x = (i / 4) % width, y = Math.floor(i / 4 / width);
    x0 = Math.min(x0, x);
    y0 = Math.min(y0, y);
    x1 = Math.max(x1, x);
    y1 = Math.max(y1, y);
    pixels++;
  }
  const contrast = { sampledPixels, weakPixels, unknownPixels,
    meanRatio: sampledPixels ? Number((sum / sampledPixels).toFixed(2)) : null };
  return { pixels, corePixels, hiddenCorePixels, contrast, box: pixels ? [x0, y0, x1 + 1, y1 + 1] : null };
}

// Compare two renders of one validated tree. Never reconstruct the givens from a
// second model response: points and labels must stay fixed when hiding auxiliaries.
function geometryLayers(root) {
  const top = root.children.filter(node => typeof node !== "string");
  const groups = top.filter(node => node.name === "g");
  const description = top.find(node => node.name === "desc");
  if (groups.length !== 2 || groups[0].attributes.id !== "given" || groups[1].attributes.id !== "aux" ||
      top.some(node => !["desc", "title", "rect", "g"].includes(node.name)) ||
      !description || !content(description).trim()) {
    throw new Error("Expected a construction description, given and aux layers");
  }
  return { given: groups[0], aux: groups[1], description: content(description).trim() };
}

const digest = bytes => createHash("sha256").update(bytes).digest("hex");
const render = xml => sharp(Buffer.from(xml), { limitInputPixels: 5000000 })
  .timeout({ seconds: 8 }).ensureAlpha().raw().toBuffer();
const raster = (tree, omit, opaqueInk) => render(serialize(tree, omit, opaqueInk));

async function renderCanvas(source) {
  const document = parse(source);
  const { root, width, height } = document;
  const full = await raster(root);
  if (full.length !== width * height * 4) throw new Error("Unexpected raster size");
  const encode = pixels => sharp(pixels, { raw: { width, height, channels: 4 } }).png().toBuffer();
  return { ...document, full, encode, raster };
}

async function inspect(source, spec = {}, { geometry = false } = {}) {
  checkSpec(spec);
  // Some authors add prose or a proof around the drawing. Pass only the
  // authenticated SVG to the next turn, never the accompanying answer.
  let fragment;
  if (geometry && typeof source === "string") {
    const open = source.search(/<svg[\s>]/);
    const close = source.indexOf("</svg>");
    const end = close + "</svg>".length;
    if (open < 0 || close <= open || /<svg[\s>]/.test(source.slice(open + 1)) ||
        source.includes("</svg>", end)) throw new Error("Expected one complete geometry SVG");
    if (open || end !== source.length) {
      fragment = { start: Buffer.byteLength(source.slice(0, open)), end: Buffer.byteLength(source.slice(0, end)) };
      source = source.slice(open, end);
    }
  }
  const { root, texts, rectangles, width, height, viewBox, full, encode } = await renderCanvas(source);
  const issues = [], warnings = [], labels = [];
  if (spec.width !== undefined && width !== spec.width || spec.height !== undefined && height !== spec.height) {
    issues.push("Canvas size differs from the brief");
  }
  if (spec.matchViewBox && viewBox?.join() !== [0, 0, width, height].join()) issues.push("viewBox mismatch");
  for (const { node, isolated, size, font } of texts) {
    const text = content(node).trim();
    const ink = serialize(isolated), opaque = serialize(isolated, undefined, true);
    const mask = await render(ink);
    const coverage = ink === opaque ? mask : await render(opaque);
    const metrics = bounds(full, await raster(root, node), mask, coverage, width, height);
    const { pixels, box, corePixels, hiddenCorePixels, contrast } = metrics;
    if (!pixels) issues.push(`No visible pixels: ${text}`);
    else if (hiddenCorePixels > corePixels * 0.1) warnings.push(`Partly hidden text: ${text}`);
    if (pixels && (!contrast.sampledPixels || contrast.unknownPixels)) warnings.push(`Incomplete text contrast: ${text}`);
    if (contrast.weakPixels > contrast.sampledPixels * 0.1) warnings.push(`Low text contrast: ${text}`);
    if (spec.minFontSize && !(size >= spec.minFontSize)) issues.push(`Check font size: ${text}`);
    if (spec.fontFamily && font?.split(",")[0].trim().replaceAll(/['"]/g, "") !== spec.fontFamily) {
      issues.push(`Check font family: ${text}`);
    }
    if (box) {
      const [l, t, r, b] = box;
      if (!l || !t || r === width || b === height) warnings.push(`Touches canvas edge: ${text}`);
      for (const prior of labels) {
        if (!prior.box) continue;
        const [pl, pt, pr, pb] = prior.box;
        if (l < pr && r > pl && t < pb && b > pt) warnings.push(`Overlapping bounds: ${prior.text} / ${text}`);
      }
    }
    labels.push({ text, size, font, ...metrics });
  }
  if (spec.texts) {
    const remaining = [...spec.texts];
    for (const { text } of labels) {
      const index = remaining.indexOf(text);
      if (index === -1) issues.push(`Unexpected text: ${text}`);
      else remaining.splice(index, 1);
    }
    for (const missing of remaining) issues.push(`Missing text: ${missing}`);
  }
  const png = await encode(full);
  const report = { sha256: digest(source), png_sha256: digest(png), renderer: sharp.versions.rsvg,
    width, height, viewBox, labels, rectangles, issues, warnings };
  if (!geometry) return { png, report };
  const { given, aux, description } = geometryLayers(root);
  const base = await raster(root, aux);
  if (base.equals(full)) issues.push("Auxiliary layer has no visible effect");
  const background = { ...root, children: root.children.filter(node => node !== aux && node !== given) };
  if (base.equals(await raster(background))) issues.push("Given layer has no visible effect");
  const givenPng = await encode(base);
  report.geometry = { description, given_sha256: digest(givenPng) };
  if (fragment) report.geometry.fragment = fragment;
  return { png, givenPng, report };
}

async function main() {
  const { values } = parseArgs({ options: Object.fromEntries(
    ["input", "field", "output", "spec"].map(key => [key, { type: "string" }])) });
  if (!values.input || !values.output) throw new Error("Expected --input and --output");
  const input = fs.readFileSync(values.input, "utf8");
  if (values.field && !["teacher_work", "student_answer"].includes(values.field)) throw new Error("Unexpected field");
  const source = values.field ? JSON.parse(input)[values.field] : input;
  const spec = values.spec ? JSON.parse(fs.readFileSync(values.spec, "utf8")) : {};
  const { png, report } = await inspect(source, spec);
  fs.mkdirSync(path.dirname(values.output), { recursive: true });
  fs.mkdirSync(values.output);
  fs.writeFileSync(path.join(values.output, "render.png"), png, { flag: "wx" });
  fs.writeFileSync(path.join(values.output, "inspection.json"), JSON.stringify(report, null, 2), { flag: "wx" });
  console.log(`${report.labels.length} labels, ${report.issues.length} issues, ${report.warnings.length} warnings`);
  if (report.issues.length) process.exitCode = 2;
}

module.exports = { inspect, renderCanvas, digest, pixelChanged };
if (require.main === module) main().catch(error => { console.error(error.message); process.exitCode = 1; });
