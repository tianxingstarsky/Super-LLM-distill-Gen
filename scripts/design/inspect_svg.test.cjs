"use strict";
const { test } = require("node:test");
const { createHash } = require("node:crypto");
const assert = require("node:assert/strict");
const { inspect } = require("./inspect_svg.cjs");
const { measure } = require("./measure_svg.cjs");
const { examples } = require("../../configs/tutor-design.json");

test("the profile examples expose markup, lettering and chart errors in their own briefs", async () => {
  const pair = topic => {
    const cases = examples.filter(sample => sample.question.includes(topic));
    assert.deepEqual(cases.map(sample => sample.verdict).sort(), ["pass", "revise"]);
    return cases;
  };
  for (const example of pair("160×60")) {
    if (example.verdict === "revise") await assert.rejects(inspect(example.draft), /one raw SVG/);
    else assert.deepEqual((await inspect(example.draft, { width: 160, height: 60 })).report.issues, []);
  }
  for (const example of pair("东门入口")) {
    const { png, report } = await inspect(example.draft, { width: 400, height: 120, texts: ["东门入口"] });
    assert.equal(report.png_sha256, createHash("sha256").update(png).digest("hex"));
    assert.equal(report.labels[0].pixels > 0, example.verdict === "pass");
    assert.equal(report.issues.length === 0, example.verdict === "pass");
  }
  for (const example of pair("320×80")) {
    const { report } = await inspect(example.draft, { width: 320, height: 80, texts: [] });
    assert.deepEqual(report.issues, []);
    const [a, b] = report.rectangles;
    assert.equal(3 * a.width === 2 * b.width, example.verdict === "pass");
  }
});

const fragment = body => `<svg xmlns="http://www.w3.org/2000/svg" width="400" height="120">${body}</svg>`;
test("independent projections retain transforms and distinguish overlap from visible change", async () => {
  const pair = '<g transform="translate(7 11)"><rect id="base" width="10" height="8"/>' +
    '<g id="ink" opacity="0.3"><rect x="8" width="4" height="5" fill="red"/></g></g>';
  const source = fragment(pair + '<rect width="400" height="120" fill="white"/>');
  const { metrics, artifact_sha256, image_hashes } = await measure(source, "base", "ink");
  const { report } = await inspect(source);
  assert.equal(artifact_sha256, report.sha256);
  assert.deepEqual(image_hashes, [report.png_sha256]);
  assert.deepEqual(metrics, {
    width: 400, height: 120, body_left: 7, body_top: 11, body_right: 17, body_bottom: 19,
    body_pixels: 80, body_changed_pixels: 0,
    detail_left: 15, detail_top: 11, detail_right: 19, detail_bottom: 16,
    detail_pixels: 20, detail_changed_pixels: 0, overlap_pixels: 10,
    detail_outside_pixels: 10, detail_outside_ratio: 0.5,
  });
  const shown = await measure(fragment(pair), "base", "ink");
  assert.equal(shown.metrics.detail_changed_pixels, 20);
  assert.equal(shown.metrics.overlap_pixels, metrics.overlap_pixels);
  await assert.rejects(measure(fragment(pair + pair), "base", "ink"), /exactly one/);
  await assert.rejects(measure(fragment(pair + "<script/>"), "base", "ink"), /Unsupported/);
});

test("hiding an auxiliary line restores the exact given drawing", async () => {
  const given = '<g id="given"><path d="M10 10H110V110Z" stroke="#124" fill="none"/></g>';
  const draw = body => inspect(fragment('<desc>Drop a perpendicular</desc>' + given +
    '<g id="aux">' + body + '</g>'), {}, { geometry: true });
  const plain = await inspect(fragment(given));
  const { png, givenPng, report } = await draw('<path d="M110 10L60 60" stroke="red"/>');
  const svg = fragment('<desc>作垂线</desc>' + given + '<g id="aux"><path d="M110 10L60 60" stroke="red"/></g>');
  const surrounded = "原答 🎯\n" + svg + "\n备注";
  const mixed = await inspect(surrounded, {}, { geometry: true });
  const { start, end } = mixed.report.geometry.fragment;
  assert.equal(Buffer.from(surrounded).subarray(start, end).toString(), svg);
  assert.deepEqual(mixed.png, png);
  await assert.rejects(inspect(svg + svg, {}, { geometry: true }), /one complete/);
  assert.deepEqual(givenPng, plain.png);
  assert.notDeepEqual(png, plain.png);
  assert.equal(report.geometry.given_sha256, plain.report.png_sha256);
  assert.deepEqual(report.issues, []);
  assert.match((await draw("")).report.issues[0], /Auxiliary/);
  await assert.rejects(inspect(fragment(given), {}, { geometry: true }), /layers/);
});

test("a visible label cannot replace missing copy, a mismatched canvas or required type size", async () => {
  const source = fragment('<g font-size="20"><text x="20" y="60">A &amp; B</text></g>');
  const { report } = await inspect(source, { texts: ["A & B", "A & B"], width: 600, minFontSize: 22 });
  assert.deepEqual(report.issues, ["Canvas size differs from the brief", "Check font size: A & B", "Missing text: A & B"]);
});

test("only bounded local drawing primitives enter the renderer", async () => {
  for (const body of [
    "<script/>", '<rect onclick="run()"/>', '<image href="file:///example"/>',
    '<rect fill="u&#114;l(#paint)"/>', '<g style="fill:red"/>', "<?xml-stylesheet?>",
    "<!DOCTYPE svg>", "<g>".repeat(25) + "</g>".repeat(25),
  ]) await assert.rejects(inspect(fragment(body)), /Unsupported|doctype/);
  await assert.rejects(inspect(fragment('<rect width="2" width="3"/>')), /duplicate attribute/);
  await assert.rejects(inspect(fragment("").replace('width="400"', 'width="50000"')), /bounded/);
});

test("misspelled acceptance settings cannot silently skip a requirement", async () => {
  await assert.rejects(inspect(fragment(""), { text: ["入口"] }), /Invalid inspection setting/);
});

test("same-ink title and a venue crossing a gap in its background are not clear copy", async () => {
  const source = `<svg xmlns="http://www.w3.org/2000/svg" width="1440" height="900">
    <rect width="1440" height="900" fill="#F6EFE2"/>
    <path d="M0 810H620V900H0Z M820 800H1440V900H820Z" fill="#1C3A2E"/>
    <g fill="#F6EFE2" font-family="Microsoft YaHei">
      <text x="100" y="148" font-size="96" font-weight="900" letter-spacing="8">退潮之后</text>
      <text x="590" y="878" font-size="30" letter-spacing="1">海岸自然博物馆 · 一层</text>
    </g>
  </svg>`;
  const { report } = await inspect(source);
  assert.deepEqual(report.issues, ["No visible pixels: 退潮之后"]);
  assert.deepEqual(report.warnings, ["Partly hidden text: 海岸自然博物馆 · 一层"]);
});

test("contrast uses the actual backdrop and composited opacity, without changing acceptance", async () => {
  const background = '<rect width="400" height="120" fill="#f0e6d0"/>';
  const lettering = '<text x="20" y="80" font-size="72" fill="#f5eddd">Tide</text>';
  const dark = lettering.replace("#f5eddd", "#16352b");
  const measure = async body => {
    const { report } = await inspect(fragment(body));
    assert.deepEqual(report.issues, []);
    return { ...report.labels[0].contrast, warnings: report.warnings };
  };
  for (const body of [background + lettering, background + '<g opacity="0.15">' + dark + '</g>']) {
    const faint = await measure(body);
    assert.ok(faint.sampledPixels > 0 && faint.meanRatio < 2);
    assert.equal(faint.weakPixels, faint.sampledPixels);
    assert.deepEqual(faint.warnings, ["Low text contrast: Tide"]);
  }
  const clear = await measure(background + dark);
  assert.ok(clear.meanRatio > 8);
  assert.deepEqual(clear.warnings, []);
  const transparent = await measure(dark);
  assert.equal(transparent.meanRatio, null);
  assert.ok(transparent.unknownPixels > 0);
  assert.deepEqual(transparent.warnings, ["Incomplete text contrast: Tide"]);
});
