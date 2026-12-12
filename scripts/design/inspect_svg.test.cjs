"use strict";
const { test } = require("node:test");
const { createHash } = require("node:crypto");
const assert = require("node:assert/strict");
const { inspect } = require("./inspect_svg.cjs");
const { examples } = require("../../configs/tutor-design.json");

test("the profile examples differ in visible lettering after composition", async () => {
  for (const example of examples) {
    const { png, report } = await inspect(example.draft, { width: 400, height: 120, texts: ["东门入口"] });
    assert.equal(report.png_sha256, createHash("sha256").update(png).digest("hex"));
    assert.equal(report.labels[0].pixels > 0, example.verdict === "pass");
    assert.equal(report.issues.length === 0, example.verdict === "pass");
  }
});

const fragment = body => `<svg xmlns="http://www.w3.org/2000/svg" width="400" height="120">${body}</svg>`;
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
