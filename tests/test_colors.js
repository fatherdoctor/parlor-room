// The main color that the person chooses: the contrast of each ready set and of hard colors of the person's own, in both
// schemes, the fallback of a bad value, and the copy that look-start.js reads. test_colors_browser.js has the page.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { web } = require("./web_source.js");

const read = name => fs.readFileSync(path.join(web, name), "utf8");
// What tests/test_looks.js checks for the standard, with the tokens that follow --main by their own name.
const MEMBERS = ["teal", "blue", "violet", "rose", "amber", "green", "slate", "brown"].map(name => `look-${name}`);
const PAIRS = [
  ...["page", "panel", "raised", "current", "bubble", "approval"].map(ground => ["text", ground, 4.5]),
  ...["page", "panel", "raised", "current", "bubble"].map(ground => ["muted", ground, 4.5]),
  ...["page", "bubble"].map(ground => ["hover-muted", ground, 4.5]),
  ...["page", "panel", "raised", "bubble", "mark", "current"].map(ground => ["main", ground, 4.5]),
  ["on-main", "main", 4.5], ["on-mine", "mine", 4.5], ["on-send", "send", 4.5], ["on-mark", "mark", 4.5], ["person", "bubble", 4.5],
  ...["page", "panel", "approval"].map(ground => ["amber", ground, 4.5]),
  ...["page", "panel", "bubble"].map(ground => ["error", ground, 4.5]),
  ...["page", "panel", "raised"].flatMap(ground => MEMBERS.map(name => [name, ground, 4.5])),
  ...["page", "panel", "raised"].map(ground => ["edge", ground, 3]),
  ...["ok", "amber", "error", "muted"].map(dot => [dot, "panel", 3]), ["ok", "raised", 3],
];
// The person's message stands out by its ground, but not in a set that chose a quiet one.
const WORKED_OUT = [["mine", "page", 2]];
const OWN_SHADES = [["text", "header", 4.5], ["muted", "header", 4.5], ["busy", "page", 4.5], ["send", "panel", 3],
  ...["ok", "amber", "error"].map(dot => [dot, "header", 3]), ["main", "header", 3],
  ...["text", "muted", ...MEMBERS].map(name => [name, "theirs", 4.5])];

// The tokens of the default look in each scheme.
function tokens() {
  const css = read("look-clubhouse/look.css").replace(/\/\*[\s\S]*?\*\//g, "");
  const block = selector => {
    const start = css.indexOf(`${selector} {`);
    assert(start >= 0, selector);
    return Object.fromEntries([...css.slice(start, css.indexOf("}", start)).matchAll(/--([a-z-]+):\s*([^;]+);/g)]
      .map(([, name, value]) => [name, value.trim()]));
  };
  const dark = block('[data-look="clubhouse"]');
  return { dark, light: { ...dark, ...block('[data-look="clubhouse"][data-scheme="light"]') } };
}

async function main() {
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), "parlor-room-colors-"));
  try {
    fs.cpSync(path.join(web, "lib"), folder, { recursive: true });
    fs.writeFileSync(path.join(folder, "package.json"), '{"type": "module"}');
    const { CHOSEN, COLOR_SETS, GROUNDS, MINIMUM, STANDARD, TINTED, contrast, knownChoice, readable, shadesOf } =
      await import(pathToFileURL(path.join(folder, "colors.js")).href);
    const look = tokens();
    assert.equal(MINIMUM, 4.5);
    assert.equal(contrast("#000000", "#ffffff"), 21);

    // The one table: each set and each hard color of one's own, in both schemes, against every pair that the page uses.
    const hard = { white: "#ffffff", black: "#000000", yellow: "#ffff00", "mid gray": "#808080", blue: "#0000ff",
      red: "#ff0000", "pale pink": "#ffeef2", "dark green": "#002200" };
    const table = [...Object.keys(COLOR_SETS).map(name => [name, name]),
      ...Object.entries(hard).map(([name, color]) => [`own ${name}`, color])];
    for (const [name, choice] of table) {
      for (const scheme of ["dark", "light"]) {
        const shades = shadesOf(choice, scheme, look[scheme]);
        for (const color of Object.values(shades)) assert.match(color, /^#[0-9a-f]{6}$/);
        const page = { ...look[scheme], ...shades };
        // A token can name another one, such as var(--main).
        for (const [token, value] of Object.entries(page)) {
          const other = /^var\(--([a-z-]+)\)$/.exec(value)?.[1];
          if (other) page[token] = page[other];
        }
        for (const [front, back, minimum] of [...PAIRS, ...(COLOR_SETS[choice]?.shades ? OWN_SHADES : WORKED_OUT)]) {
          const ratio = contrast(page[front], page[back]);
          assert(ratio >= minimum, `${name}, ${scheme}: ${front} on ${back} is ${ratio.toFixed(2)}, not ${minimum}`);
        }
        // A ready set is chosen well: the page does not have to correct it.
        if (COLOR_SETS[choice]) assert.equal(page.main, COLOR_SETS[choice][scheme], `${name}, ${scheme}`);
        // The members, the status dots, errors and approvals keep their colors.
        const kept = COLOR_SETS[choice]?.shades ? /^(look-|ok|error|failed|person$)/ : /^(look-|ok|amber|error|failed|approval|person$)/;
        for (const token of Object.keys(shades)) assert.doesNotMatch(token, kept);
      }
    }
    // A set with shades of its own gives the same tokens in both schemes, and the page clears each of them again.
    for (const { shades } of Object.values(COLOR_SETS)) {
      if (shades) assert.deepEqual(Object.keys(shades.dark), Object.keys(shades.light));
      for (const name of Object.keys(shades?.dark ?? {})) assert(CHOSEN.includes(name), name);
    }

    // The grounds follow the choice: warm ones are redder than blue, green ones greener than red, and gray ones gray.
    const ground = choice => [1, 3, 5].map(at => parseInt(shadesOf(choice, "dark", look.dark).bubble.slice(at, at + 2), 16));
    assert(ground("warm")[0] > ground("warm")[2] && ground("green")[1] > ground("green")[0]);
    assert(Math.max(...ground("#808080")) - Math.min(...ground("#808080")) <= 1);

    // A color that is readable stays as it is; one that is not moves only as far as it must.
    for (const color of Object.values(hard)) {
      for (const scheme of ["dark", "light"]) {
        const grounds = GROUNDS.map(name => look[scheme][name]);
        const least = shade => Math.min(...grounds.map(name => contrast(shade, name)));
        const shade = readable(color, scheme, grounds);
        assert(least(shade) >= 4.5);
        if (least(color) >= 4.5) assert.equal(shade, color);
        else assert(least(shade) < 4.8, `${color} in ${scheme} moved too far: ${shade}`);
      }
    }

    // A bad value is the standard, and the standard changes nothing. So does a choice for a look without --main.
    for (const bad of [undefined, null, "", 7, {}, ["warm"], "pink", "constructor", "#fff", "#GGGGGG", "#FFFFFF", "#ffffff;", "red"]) {
      assert.equal(knownChoice(bad), STANDARD, String(bad));
      assert.deepEqual(shadesOf(bad, "dark", look.dark), {}, String(bad));
    }
    assert.deepEqual(shadesOf("warm", "dark", {}), {});
    // Each token that takes the hue is one of the look, in both schemes.
    for (const name of TINTED) assert.match(`${look.dark[name]}${look.light[name]}`, /^(#[0-9a-f]{6}){2}$/, name);

    // The server takes the same names.
    const [, names] = /^COLOR_SETS = \(([^)]*)\)/m.exec(fs.readFileSync(path.join(web, "../settings_api.py"), "utf8"));
    assert.deepEqual([...names.matchAll(/"([a-z]+)"/g)].map(([, name]) => name),
      Object.keys(COLOR_SETS).filter(name => name !== STANDARD));

    // look-start.js puts the copy on the page before the first paint, and a damaged copy puts nothing there.
    const start = copy => {
      const set = {};
      const root = { dataset: {}, style: { setProperty: (name, value) => { set[name] = value; } } };
      new Function("document", "localStorage", "matchMedia", read("look-start.js"))(
        { documentElement: root, getElementById: () => null },
        { getItem: key => (key === "parlor-room-colors" ? copy : null) }, () => ({ matches: true }));
      if (root.dataset.colors) set.colors = root.dataset.colors;
      return set;
    };
    assert.match(read("settings/colors.js"), /COLORS_KEY = "parlor-room-colors"/);
    const copy = { choice: "warm", dark: shadesOf("warm", "dark", look.dark), light: shadesOf("warm", "light", look.light) };
    assert.deepEqual(start(JSON.stringify(copy)), { colors: "warm",
      ...Object.fromEntries(Object.entries(copy.dark).map(([name, color]) => [`--${name}`, color])) });
    for (const bad of [null, "", "{", "null", "7", '{"dark":{"main":"red","page":"url(x)","a b":"#ffffff"}}']) {
      assert.deepEqual(start(bad), {}, String(bad));
    }
  } finally {
    fs.rmSync(folder, { recursive: true });
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
