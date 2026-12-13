// Render the author's two layers and prepare a local manifest for --revise-from.
// The tutor verifies the original receipts and the PNG against the same SVG on use.
"use strict";
const fs = require("node:fs");
const path = require("node:path");
const { parseArgs } = require("node:util");
const { inspect } = require("./inspect_svg.cjs");

async function renderGeometry(run, output, only) {
  const read = file => JSON.parse(fs.readFileSync(path.join(run, file), "utf8"));
  const { cases, task_profile: profile } = read("manifest.json");
  if (profile?.id !== "olympiad-vision" || profile.version !== "geometry-draw-1.0") {
    throw new Error("Expected a tutor-geometry-draw run");
  }
  if (only && !cases.some(row => row.case_id === only)) throw new Error("Unknown case");
  fs.mkdirSync(path.dirname(output), { recursive: true });
  fs.mkdirSync(output);
  const rows = [];
  for (const { case_id: id, question, image } of cases) {
    if (only && only !== id) continue;
    if (!/^[a-zA-Z0-9_-]{1,80}$/.test(id)) throw new Error("Invalid case ID");
    try {
      const draft = read(path.join(id, "outcome.json"));
      const { png, givenPng, report } = await inspect(draft.teacher_work, {}, { geometry: true });
      const dir = path.join(output, id);
      fs.mkdirSync(dir);
      const save = (name, bytes) => fs.writeFileSync(path.join(dir, name), bytes, { flag: "wx" });
      save("render.png", png);
      save("given.png", givenPng);
      save("inspection.json", JSON.stringify(report, null, 2));
      if (report.issues.length) throw new Error(report.issues.join(", "));
      if (draft.status !== "review_passed") throw new Error("Unapproved sketch: " + draft.status);
      const row = { case_id: id, question, render_report: id + "/inspection.json" };
      if (image) {
        const header = /^data:image\/(png|jpeg);base64,/.exec(image);
        if (!header) throw new Error("Expected a frozen exercise image");
        const file = "exercise." + header[1];
        save(file, Buffer.from(image.slice(header[0].length), "base64"));
        row.image = id + "/" + file;
      }
      rows.push(JSON.stringify(row));
      console.log(id, "rendered", ...report.warnings);
    } catch (error) {
      console.error(id, error.message);
      process.exitCode = 2;
    }
  }
  if (rows.length) fs.writeFileSync(path.join(output, "solve.jsonl"), rows.join("\n") + "\n", { flag: "wx" });
}

const { values } = parseArgs({ options: Object.fromEntries(
  ["run", "output", "case"].map(key => [key, { type: "string" }])) });
if (!values.run || !values.output) throw new Error("Expected --run and --output");
renderGeometry(values.run, values.output, values.case).catch(error => {
  console.error(error.message);
  process.exitCode = 1;
});
