// The one place the tests learn which files make up the page. A new module or stylesheet needs no test edit:
// the asset list comes from the table parlor_room/assets.py scans, the scripts from the web folder, and the
// stylesheets from the links in index.html, in page order.
const fs = require("node:fs");
const path = require("node:path");
const { execFileSync } = require("node:child_process");

const root = path.join(__dirname, "..");
const web = path.join(root, "parlor_room/web");
const html = fs.readFileSync(path.join(web, "index.html"), "utf8");

// Every path the server answers with a page file, such as "/" and "/app.js". Python builds the table, so the tests
// serve exactly what the server serves, with the same rules for links, dot files and file kinds.
const table = JSON.parse(execFileSync("python3", ["-I", "-c",
  "import json, sys; sys.path.insert(0, sys.argv[1]); from parlor_room.assets import TABLE; print(json.dumps(TABLE))",
  root], { encoding: "utf8" }));
const assets = Object.entries(table).map(([route, [name]]) => ({ route, name }));
if (!assets.some(asset => asset.route === "/app.js")) throw new Error("parlor_room/assets.py TABLE was not read");

// For a Playwright page.route handler: serve the page files as the server does, and 404 anything else.
function serveApp(route, file) {
  const asset = assets.find(item => item.route === file);
  if (asset) return route.fulfill({ path: path.join(web, asset.name) });
  return route.fulfill({ status: 404 });
}

// Every script of the page except the vendored one, in web/ and in its folders.
const scripts = assets.map(asset => asset.name).filter(name => name.endsWith(".js") && !name.startsWith("vendor/"));

// The page's own scripts: the entry module, the core files that came from v0.1, and the ui-*.js file of each feature
// folder. A ui-*.js file directly in web/ only forwards its v0.1 address, so it holds nothing to read.
const appModules = ["app.js", "core/api.js", "core/legacy-dom.js", "core/stream.js",
  ...scripts.filter(name => /^[^/]+\/ui-[^/]+\.js$/.test(name)).sort()];

// The app's scripts as one text, without import lines or export keywords, for tests that match the source.
function appSource() {
  return appModules.map(name => fs.readFileSync(path.join(web, name), "utf8")
    .replace(/^import [^;]*;$/gm, "").replace(/^export /gm, "")).join("\n");
}

// The top-level declarations with these names, as script text a test can run in a vm context. A function or a
// multi-line declaration ends at the first line that starts with "}". A name that is missing or declared twice
// throws, so a test never runs the wrong code. `text` replaces the app's scripts (to check a baseline file).
function declarations(names, text = appSource()) {
  const lines = text.split("\n");
  return names.map(name => {
    const start = new RegExp(`^(export )?((async )?function\\*? ${name}\\(|(const|let|var) ${name}\\b)`);
    const found = lines.flatMap((line, index) => start.test(line) ? [index] : []);
    if (found.length !== 1) throw new Error(`${name}: ${found.length} top-level declarations`);
    const [first] = found;
    let last = first;
    if (!/;\s*$/.test(lines[first])) while (!lines[++last].startsWith("}"));
    return lines.slice(first, last + 1).join("\n").replace(/^export /, "");
  }).join("\n");
}

// The page's stylesheets as one text, in the order index.html links them.
const stylesheets = Array.from(html.matchAll(/<link rel="stylesheet" href="\/([^"]+)">/g), ([, name]) => name);

function css() {
  return stylesheets.map(name => fs.readFileSync(path.join(web, name), "utf8")).join("\n");
}

// One whole module as a script, for a test that runs all of it on objects of its own.
const moduleScript = name => fs.readFileSync(path.join(web, name), "utf8").replace(/^import [^;]*;$/gm, "").replace(/^export /gm, "");

module.exports = { web, assets, serveApp, scripts, appModules, appSource, moduleScript, declarations, stylesheets, css };
