// The looks: the folders against the list, what a style file may hold, the contrast of its tokens, the choice in
// Settings, a second look, a look that does not load, and the face of each member.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { assets, web } = require("./web_source.js");
const { FakeNode, blocked, fakeDocument, memoryStorage, settle } = require("./test_device_prefs.js");

const read = name => fs.readFileSync(path.join(web, name), "utf8");
const folders = fs.readdirSync(web, { withFileTypes: true })
  .filter(entry => entry.isDirectory() && entry.name.startsWith("look-")).map(entry => entry.name.slice(5)).sort();
// The link of the default look in the head of the page.
const HEAD_LINK = /<link rel="stylesheet" id="default-look" href="(\/look-([a-z]+)\/look\.css)">/;
const tokensOf = body => Object.fromEntries([...body.matchAll(/--([a-z-]+):\s*([^;]+);/g)].map(([, name, value]) =>
  [name, value.trim()]));

// Each rule of a stylesheet as { selectors, body }, with the rules inside @media among them, and each @keyframes name.
function parse(text) {
  const rules = [];
  const keyframes = [];
  const walk = css => {
    let start = 0;
    while (true) {
      const open = css.indexOf("{", start);
      if (open < 0) {
        assert.equal(css.slice(start).trim(), "", "text outside a rule");
        return;
      }
      let depth = 1;
      let end = open + 1;
      while (depth) {
        assert(end < css.length, "a rule is not closed");
        depth += css[end] === "{" ? 1 : css[end] === "}" ? -1 : 0;
        end += 1;
      }
      const head = css.slice(start, open).trim();
      const body = css.slice(open + 1, end - 1);
      start = end;
      if (head.startsWith("@media") || head.startsWith("@supports")) walk(body);
      else if (head.startsWith("@keyframes")) keyframes.push(head.split(/\s+/)[1]);
      else {
        assert(!head.startsWith("@"), `${head} is not allowed in a look`);
        // Commas inside :is(...) do not end a selector.
        rules.push({ selectors: head.split(/,(?![^(]*\))/).map(item => item.trim()), body });
      }
    }
  };
  walk(text.replace(/\/\*[\s\S]*?\*\//g, ""));
  return { rules, keyframes };
}

const LUMINANCE = [0.2126, 0.7152, 0.0722];
function luminance(color) {
  assert.match(color, /^#[0-9a-f]{6}$/, "a contrast token is six-digit hex");
  return LUMINANCE.reduce((sum, weight, index) => {
    const channel = parseInt(color.slice(1 + index * 2, 3 + index * 2), 16) / 255;
    return sum + weight * (channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4);
  }, 0);
}
function contrast(first, second) {
  const [low, high] = [luminance(first), luminance(second)].sort((a, b) => a - b);
  return (high + 0.05) / (low + 0.05);
}

// The pairs of tests/test_theme_contrast.py, because a look colors the same page, and the members' names.
const NAMES = ["teal", "blue", "violet", "rose", "amber", "green", "slate", "brown"].map(name => `look-${name}`);
const PAIRS = [
  ...["page", "panel", "raised", "current", "bubble", "approval"].map(ground => ["text", ground, 4.5]),
  ...["page", "panel", "raised", "current", "bubble"].map(ground => ["muted", ground, 4.5]),
  ...["page", "bubble"].map(ground => ["hover-muted", ground, 4.5]),
  ...["page", "panel", "raised", "bubble"].map(ground => ["accent", ground, 4.5]),
  ["accent", "mark", 4.5], ["on-accent", "accent", 4.5], ["on-send", "send", 4.5],
  ...["page", "panel", "approval"].map(ground => ["amber", ground, 4.5]),
  ...["page", "panel", "bubble"].map(ground => ["error", ground, 4.5]),
  ...["page", "panel", "raised"].flatMap(ground => NAMES.map(name => [name, ground, 4.5])),
  ["ok", "raised", 3], ["send", "panel", 3],
  ...["ok", "amber", "error", "muted"].map(dot => [dot, "panel", 3]),
];
// More pairs of one look: the tokens that only its own style file has.
const OWN_PAIRS = {
  clubhouse: [
    ["person", "bubble", 4.5], ["on-mine", "mine", 4.5], ["mine", "page", 2], ["on-mark", "mark", 4.5], 
    ["signal", "panel", 4.5], ["signal", "page", 4.5], ["on-accent", "signal", 4.5], 
    ["on-accent", "ok", 4.5], ["ok", "panel", 4.5], ["amber", "raised", 4.5],
    ["edge", "page", 3], ["edge", "panel", 3], ["edge", "raised", 3],
  ],
};

async function checkFolder(name) {
  const root = `[data-look="${name}"]`;
  const { rules, keyframes } = parse(read(`look-${name}/look.css`));
  for (const { selectors } of rules) {
    for (const selector of selectors) {
      assert(selector === root || selector.startsWith(`${root} `) || selector.startsWith(`${root}[data-scheme=`)
        || selector.startsWith(`${root}[data-colors=`),
        `look-${name}: "${selector}" reaches outside the look`);
    }
  }
  for (const frames of keyframes) assert(frames.startsWith(`${name}-`), `look-${name}: @keyframes ${frames}`);

  // Everything a look shows is in its own folder: the page's security header refuses data: and other sites.
  const served = new Set(assets.map(asset => asset.name));
  for (const [, , file] of read(`look-${name}/look.css`).matchAll(/url\((["']?)([^"')]*)\1\)/g)) {
    assert(served.has(`look-${name}/${file}`), `look-${name}: url(${file}) is not a file of the folder`);
  }

  const { default: look } = await import(pathToFileURL(modulePath(`look-${name}/look.js`)).href);
  assert.equal(look.name, name);
  assert(look.label && look.schemes.length);
  for (const scheme of look.schemes) assert(["dark", "light"].includes(scheme));
  assert.equal(new Set(look.faces).size, look.faces.length);
  // A room holds at most eight agents, so eight faces keep them apart.
  assert(look.faces.length >= 8, `look-${name}: at least 8 faces`);
  assert(!look.faces.includes("blank") && !look.faces.includes(look.person));
  const all = [...look.faces, ...look.more ?? []];
  assert.equal(new Set(all).size, all.length, "no face stands twice");
  for (const face of [...all, look.person]) {
    assert(rules.some(({ selectors }) => selectors.some(selector => selector.includes(`[data-face="${face}"]`))),
      `look-${name}: no rule draws the face "${face}"`);
  }
  // The pictures of the rooms are a list of their own, and no agent can get one.
  assert(new Set(look.rooms).size === look.rooms.length && look.rooms.length >= 4, `look-${name}: at least 4 pictures for rooms`);
  for (const picture of look.rooms) {
    assert(![...all, look.person, "blank", "group"].includes(picture), `look-${name}: "${picture}" is a face too`);
    assert(rules.some(({ selectors }) => selectors.includes(`${root} .face[data-face="${picture}"]`)),
      `look-${name}: no rule draws the picture "${picture}"`);
  }

  const bodyOf = selector => rules.filter(rule => rule.selectors.includes(selector)).map(rule => rule.body).join("\n");
  const base = tokensOf(bodyOf(root));
  const page = Object.keys(tokensOf(read("shell/app.css").match(/:root\[data-scheme="light"\] \{([\s\S]*?)\n\}/)[1]));
  for (const scheme of look.schemes) {
    const own = tokensOf(bodyOf(`${root}[data-scheme="${scheme}"]`));
    // A color that the look leaves out would come from the page's own palette.
    const set = scheme === look.schemes[0] ? { ...base, ...own } : own;
    assert.deepEqual(page.filter(token => !(token in set)), [], `look-${name}, ${scheme}: tokens not set`);
    // A wide page can have colors of its own, on `body`. The ground of the person's own message is quiet there.
    const wide = { ...tokensOf(bodyOf(`${root} body`)), ...tokensOf(bodyOf(`${root}[data-scheme="${scheme}"] body`)) };
    const pairs = [...PAIRS, ...(OWN_PAIRS[name] ?? [])];
    for (const [place, tokens, checked] of [["phone", { ...base, ...own }, pairs],
      ["wide page", { ...base, ...own, ...wide }, pairs.filter(([front, back]) => !(front === "mine" && back === "page"))]]) {
      // A token can name another one, such as var(--main).
      for (const key of Object.keys(tokens)) {
        const other = /^var\(--([a-z-]+)\)$/.exec(tokens[key])?.[1];
        if (other) tokens[key] = tokens[other];
      }
      for (const [front, back, minimum] of checked) {
        const ratio = contrast(tokens[front], tokens[back]);
        assert(ratio >= minimum, `look-${name}, ${scheme}, ${place}: ${front} on ${back} is ${ratio.toFixed(2)}, not ${minimum}`);
      }
    }
  }
}

// Node reads a .js file as an ES module only below a package.json that says so, so the tests load a copy of web/.
const copies = [];
function copyOfPage() {
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), "parlor-room-looks-"));
  copies.push(folder);
  fs.cpSync(web, folder, { recursive: true });
  fs.writeFileSync(path.join(folder, "package.json"), '{"type": "module"}');
  return folder;
}
const plain = copyOfPage();
const modulePath = name => path.join(plain, name);

// One browser tab: look-start.js runs as in the head of the page, then looks.js starts. `extra` is { name: text of
// look.js, or null for a folder with no look.js }; each name is added to both lists, as a look that draws only the dark
// scheme. A style file loads when it exists. `scheme` is the setting of the device.
async function openTab(storage, { extra = {}, scheme = "dark", without = [] } = {}) {
  const folder = copyOfPage();
  for (const [name, text] of Object.entries(extra)) {
    fs.mkdirSync(path.join(folder, `look-${name}`));
    fs.writeFileSync(path.join(folder, `look-${name}/look.css`), `[data-look="${name}"] { }`);
    if (text !== null) fs.writeFileSync(path.join(folder, `look-${name}/look.js`), text);
  }
  for (const file of without) fs.rmSync(path.join(folder, file));
  const source = read("looks.js");
  const list = source.replace("Object.freeze([DEFAULT_LOOK", `Object.freeze([${
    Object.keys(extra).map(name => `"${name}", `).join("")}DEFAULT_LOOK`);
  assert(!Object.keys(extra).length || list !== source, "the list of looks.js was not found");
  fs.writeFileSync(path.join(folder, "looks.js"), list);

  const doc = fakeDocument([["dialog", "settings-dialog"]]);
  const root = doc.documentElement;
  doc.head = new FakeNode("head");
  root.appendChild(doc.head);
  const place = link => {
    link.remove = () => { if (link.parentNode) doc.head.removeChild(link); };
    doc.head.appendChild(link);
  };
  const readSheet = link => {
    if (!fs.existsSync(path.join(folder, link.href))) return false;
    const { rules } = parse(fs.readFileSync(path.join(folder, link.href), "utf8"));
    link.sheet = { cssRules: rules.map(({ selectors }) => ({ selectorText: selectors.join(", ") })) };
    return true;
  };
  doc.head.append = link => {
    place(link);
    setTimeout(() => {
      const type = readSheet(link) ? "load" : "error";
      link[`on${type}`]?.();
      link.fire(type);
    }, link.href.includes("slow") ? 30 : 1);
  };
  const findMeta = doc.querySelector;
  doc.querySelector = selector => {
    const href = /^link\[rel="stylesheet"\]\[href="([^"]+)"\]$/.exec(selector)?.[1];
    return href ? doc.head.childNodes.find(link => link.href === href) ?? null : findMeta(selector);
  };

  // The browser is done with the style file of the head, loaded or not, before it runs the script after it.
  const inHead = Object.assign(new FakeNode("link"), { id: "default-look", rel: "stylesheet",
    href: HEAD_LINK.exec(read("index.html"))[1] });
  place(inHead);
  readSheet(inHead);
  const startSource = read("look-start.js");
  const startList = startSource.replace("const LOOKS = {", `const LOOKS = {${
    Object.keys(extra).map(name => ` ${name}: ["dark"],`).join("")}`);
  assert(!Object.keys(extra).length || startList !== startSource, "the list of look-start.js was not found");
  new Function("document", "localStorage", "matchMedia", startList)(doc, storage, query => {
    assert.equal(query, "(prefers-color-scheme: dark)");
    return { matches: scheme === "dark" };
  });
  const first = { look: root.dataset.look, scheme: root.dataset.scheme,
    added: doc.head.childNodes.filter(link => link !== inHead) };
  const watchers = [];
  Object.assign(globalThis, {
    document: doc, window: {}, localStorage: storage,
    getComputedStyle: () => ({ getPropertyValue: () => (root.dataset.look ? " look-panel" : " plain-panel") }),
    MutationObserver: class {
      constructor(callback) { this.callback = callback; }
      observe(node, options) {
        assert.equal(node, root);
        assert.deepEqual(options, { attributeFilter: ["data-scheme"] });
        watchers.push(this.callback);
      }
    },
  });
  globalThis.requestAnimationFrame ??= callback => setTimeout(callback, 0);
  globalThis.cancelAnimationFrame ??= clearTimeout;
  const load = name => import(pathToFileURL(path.join(folder, name)).href);
  const looks = await load("looks.js");
  const { getState } = await load("core/store.js");
  const { useSlot } = await load("core/slots.js");
  const { html, render } = await load("vendor/preact-htm.js");
  const warn = console.warn;
  const warnings = [];
  console.warn = error => warnings.push(String(error));
  try {
    const before = root.dataset.look;
    const started = looks.startLooks();
    // The settings of the site can write the scheme again while the look is on its way. The look stays on.
    for (const callback of watchers) callback();
    assert.equal(root.dataset.look, before, "the start of looks.js takes no look away");
    await started;
    // The choices come from one import for each look.
    for (let turn = 0; turn < 50 && Object.keys(extra).length && !getState()["ui.look"].choices.length; turn += 1) {
      await settle();
    }
  } finally {
    console.warn = warn;
  }
  const [Setting] = useSlot("settings");
  const host = doc.getElementById("settings-dialog");
  render(html`<${Setting} />`, host);
  await settle();
  return {
    looks, host, warnings, doc, first,
    links: () => doc.head.childNodes.map(link => link.href),
    look: () => root.dataset.look,
    current: () => looks.currentLook(getState()),
    bar: () => doc.meta.getAttribute("content"),
    changeScheme(value) {
      root.dataset.scheme = value;
      for (const callback of watchers) callback();
    },
  };
}

const EMPTY = 'export default { name: "empty", label: "Empty", schemes: ["dark"], faces: [] };\n';

// The head of the page and the lists of look-start.js, which cannot import those of the modules.
async function checkHead({ DEFAULT_LOOK, LOOK_KEY }) {
  const head = read("index.html").match(/<head>([\s\S]*?)<\/head>/)[1];
  assert.equal(HEAD_LINK.exec(head)?.[2], DEFAULT_LOOK, "the head names the style file of the default look");
  // A plain script: with async, defer or type="module" the browser could paint before it.
  const places = [head.search(HEAD_LINK), head.indexOf('<script src="/look-start.js"></script>'),
    head.indexOf('<script type="module" src="/app.js"></script>')];
  assert(places.every(place => place >= 0), "the style file and both scripts are in the head");
  assert.deepEqual([...places].sort((a, b) => a - b), places, "the style file, then look-start.js, then app.js");
  for (const [tag] of read("index.html").matchAll(/<script\b[^>]*>/g)) assert.match(tag, / src="\//, "no inline script");

  const source = read("look-start.js");
  assert.doesNotMatch(source, /#[0-9a-f]{3,8}\b|\b(rgb|hsl)a?\(/i, "no color outside the folder of a look");
  assert.equal(/const DEFAULT_LOOK = "([a-z]+)";/.exec(source)[1], DEFAULT_LOOK);
  const list = new Function(`return (${/const LOOKS = (\{[^;]*\});/.exec(source)[1]});`)();
  assert.deepEqual(Object.keys(list).sort(), folders, "the list of look-start.js is the look folders");
  for (const name of folders) {
    const { default: look } = await import(pathToFileURL(modulePath(`look-${name}/look.js`)).href);
    assert.deepEqual([...list[name]].sort(), [...look.schemes].sort(), `look-start.js: the schemes of ${name}`);
  }
  const { DEVICE_PREFS } = await import(pathToFileURL(modulePath("lib/device-prefs.js")).href);
  assert.deepEqual([...source.matchAll(/saved\("([^"]+)"\)/g)].map(([, key]) => key), [DEVICE_PREFS.theme.key, "parlor-room-colors", LOOK_KEY]);
}

// What look-start.js does before any module runs, and how looks.js takes over.
async function checkStart({ DEFAULT_LOOK, LOOK_KEY }) {
  const file = name => `/look-${name}/look.css`;
  const extra = { empty: EMPTY };
  for (const [storage, why] of [[memoryStorage(), "no choice"], [memoryStorage([[LOOK_KEY, "gone"]]), "an unknown name"],
    [memoryStorage([[LOOK_KEY, "constructor"]]), "a name that every object has"],
    [blocked, "blocked storage"], [null, "no storage"]]) {
    const { first, look, links } = await openTab(storage, { extra });
    assert.equal(first.look, DEFAULT_LOOK, why);
    assert.equal(look(), DEFAULT_LOOK, why);
    assert.deepEqual(links(), [file(DEFAULT_LOOK)], `${why}: the style file is there once`);
  }

  // Another saved choice: its style file holds the first paint, and looks.js does not add it again.
  const storage = memoryStorage([[LOOK_KEY, "empty"]]);
  const chosen = await openTab(storage, { extra });
  assert.equal(chosen.first.look, "empty");
  assert.deepEqual(chosen.first.added.map(link => [link.rel, link.href, link.getAttribute("blocking")]),
    [["stylesheet", file("empty"), "render"]]);
  assert.equal(chosen.look(), "empty");
  assert.deepEqual(chosen.links(), [file(DEFAULT_LOOK), file("empty")]);
  // One that is still on its way when looks.js starts.
  const slow = await openTab(memoryStorage([[LOOK_KEY, "slow"]]), { extra: { slow: EMPTY } });
  assert.equal(slow.look(), "slow");
  assert.deepEqual(slow.links(), [file(DEFAULT_LOOK), file("slow")]);
  // Its file is missing: the default takes its place.
  const missing = await openTab(storage, { extra, without: ["look-empty/look.css"] });
  assert.equal(missing.look(), DEFAULT_LOOK);
  assert.deepEqual(missing.links(), [file(DEFAULT_LOOK)]);
  // It does not draw the light scheme: the page has its own style from the start.
  const light = await openTab(storage, { extra, scheme: "light" });
  assert.deepEqual([light.first.look, light.look()], [undefined, undefined]);

  // The scheme is there too, by the rule of lib/theme.js, because a style file has other colors for light.
  for (const [theme, device, expected] of [["light", "dark", "light"], ["dark", "light", "dark"], ["system", "light", "light"],
    ["neon", "dark", "dark"]]) {
    const { first } = await openTab(memoryStorage([["parlor-room-theme", theme]]), { scheme: device });
    assert.deepEqual([first.scheme, first.look], [expected, DEFAULT_LOOK], `${theme} on a ${device} device`);
  }

  // The style file of the default is missing: no attribute, at the start and later.
  const bare = await openTab(memoryStorage(), { without: [`look-${DEFAULT_LOOK}/look.css`] });
  assert.deepEqual([bare.first.look, bare.look()], [undefined, undefined]);
  assert.equal(bare.warnings.length, 1);
}

async function checkChoice() {
  // One look: the page gets it, and Settings has nothing to offer.
  const single = await openTab(memoryStorage());
  assert.equal(single.look(), single.looks.DEFAULT_LOOK);
  assert.equal(single.bar(), "look-panel");
  assert.equal(single.host.firstChild, null, "a choice of one is not shown");
  assert.deepEqual(single.warnings, []);

  // A second, empty look: it is offered, it can be chosen, and the choice stays on this device.
  const storage = memoryStorage([["parlor-room-look", "gone"]]);
  const tab = await openTab(storage, { extra: { empty: EMPTY } });
  assert.equal(tab.look(), tab.looks.DEFAULT_LOOK, "a look that is not in the list gives the default");
  const select = tab.doc.getElementById("look") ?? tab.host.all(node => node.localName === "select")[0];
  assert.deepEqual(select.all(node => node.localName === "option").map(option => option.textContent).sort(),
    ["Clubhouse", "Empty"]);
  select.value = "empty";
  select.fire("change");
  for (let turn = 0; turn < 50 && tab.look() !== "empty"; turn += 1) await settle();
  assert.equal(tab.look(), "empty");
  assert.equal(tab.looks.groupFace(tab.current()), "blank", "a look that draws no group sign gets the blank face");
  assert.equal(storage.values.get(tab.looks.LOOK_KEY), "empty");
  assert.equal(tab.looks.chooseLook("nowhere"), undefined);
  assert.equal(tab.look(), "empty");
  // It draws only the dark scheme, so the page has Parlor's own style in the light one.
  tab.changeScheme("light");
  assert.equal(tab.look(), undefined);
  assert.equal(tab.bar(), "plain-panel");
  tab.changeScheme("dark");
  assert.equal(tab.look(), "empty");
  assert.equal((await openTab(storage, { extra: { empty: EMPTY } })).look(), "empty", "a reload keeps the choice");
  const private_ = await openTab(blocked, { extra: { empty: EMPTY } });
  assert.equal(private_.look(), private_.looks.DEFAULT_LOOK);
  await private_.looks.chooseLook("empty");
  assert.equal(private_.look(), "empty", "a refused save keeps the look for this page");

  // Of two choices in a row the last one wins, also when the first one loads later.
  const hasty = await openTab(memoryStorage(), { extra: { empty: EMPTY, slow: EMPTY } });
  await Promise.all([hasty.looks.chooseLook("slow"), hasty.looks.chooseLook("empty")]);
  assert.equal(hasty.look(), "empty");

  // A chosen look that does not load gives way to the default.
  const broken = await openTab(memoryStorage([["parlor-room-look", "broken"]]), { extra: { broken: null } });
  assert.equal(broken.look(), broken.looks.DEFAULT_LOOK);
  assert.equal(broken.warnings.length, 1);
  assert.equal(broken.host.firstChild, null, "a look with no look.js is not offered");

  // A default that does not load leaves the page as it is without a look.
  for (const file of ["look.css", "look.js"]) {
    const bare = await openTab(memoryStorage(), { without: [`look-${single.looks.DEFAULT_LOOK}/${file}`] });
    assert.equal(bare.look(), undefined);
    assert.equal(bare.current(), null);
    assert.equal(bare.bar(), "plain-panel");
    assert.deepEqual([...bare.looks.faceWords([{ id: "agent-a" }], bare.current())], [["agent-a", "blank"]]);
  }
}

async function checkFaces() {
  const { looks, current } = await openTab(memoryStorage());
  const look = current();
  // "Everyone" has the group sign when the look has the word, else the blank face. The word is no face of an agent.
  assert.equal(looks.groupFace(look), "group", "the default look draws the sign, and the page finds it");
  assert.equal(looks.groupFace({ ...look, group: undefined }), "blank");
  assert.equal(looks.groupFace({ faces: [] }), "blank");
  assert.equal(looks.groupFace(null), "blank");
  assert(!look.faces.includes("group"));
  // The sign stands out from its ground. Both have fixed colors, so this holds in each scheme.
  const { rules } = parse(read(`look-${look.name}/look.css`));
  const bodyOf = end => rules.find(({ selectors }) => selectors.includes(`[data-look="${look.name}"] ${end}`)).body;
  const [, ground] = bodyOf(".face").match(/var\(--ground, (#[0-9a-f]{6})\)/);
  const { ink, skin } = tokensOf(bodyOf('.face[data-face="group"]'));
  assert(contrast(ink, ground) >= 3, "the heads stand out from the ground");
  assert(contrast(ink, skin) >= 3, "each face stands out from its hair");
  const agents = Array.from({ length: 8 }, (_, index) => ({ id: `agent-${index}`, role: "agent" }));
  const words = looks.faceWords([{ id: "operator", role: "operator" }, ...agents], look);
  assert.equal(words.get("operator"), look.person);
  assert.equal(new Set(words.values()).size, 9, "nobody shares a face");
  for (const agent of agents) assert(look.faces.includes(words.get(agent.id)));
  assert.deepEqual(looks.faceWords([{ id: "operator", role: "operator" }, ...agents], look), words);

  // A later member changes no earlier face.
  for (let count = 1; count < agents.length; count += 1) {
    for (const [id, word] of looks.faceWords(agents.slice(0, count), look)) assert.equal(word, words.get(id), id);
  }
  // A face word of its own stays, once; an unknown one is replaced.
  const [first, second] = look.faces;
  const own = looks.faceWords([{ id: "a", face: first }, { id: "b", face: first }, { id: "c", face: "nobody" }], look);
  assert.equal(own.get("a"), first);
  assert.equal(new Set(own.values()).size, 3);
  assert(look.faces.includes(own.get("c")));
  // An earlier member keeps its face when a later one has that word as its own.
  const [early] = looks.faceWords([{ id: "early" }], look).values();
  const late = looks.faceWords([{ id: "early" }, { id: "late", face: early }], look);
  assert.equal(late.get("early"), early);
  assert.notEqual(late.get("late"), early);
  assert(look.faces.includes(late.get("late")));
  // When a member leaves, only members after it can change. The one that wanted its face gets it.
  // The person's own choice: no other agent gets it by itself, but one that chose the same face keeps it.
  assert.notEqual(looks.faceWords([{ id: "early" }], look, early).get("early"), early);
  assert.equal(looks.faceWords([{ id: "operator", role: "operator" }], look, "fox").get("operator"), "fox");
  assert.equal(looks.faceWords([{ id: "a", face: look.more[0] }], look, look.more[0]).get("a"), look.more[0]);
  assert.equal(looks.faceWords([{ id: "late", face: early }], look).get("late"), early);
  for (const [index, gone] of agents.entries()) {
    const left = looks.faceWords(agents.filter(agent => agent !== gone), look);
    for (const agent of agents.slice(0, index)) assert.equal(left.get(agent.id), words.get(agent.id), agent.id);
    assert.equal(new Set(left.values()).size, agents.length - 1);
  }
  // A color follows the same rule: its own one stays, the strong ones come first, and a later member changes nobody.
  const colors = looks.colorWords([{ id: "operator", role: "operator" }, ...agents]);
  assert.equal(colors.has("operator"), false);
  assert.equal(new Set(colors.values()).size, 8, "nobody shares a color");
  assert.deepEqual(agents.slice(-2).map(({ id }) => colors.get(id)), ["brown", "slate"]);
  for (let count = 1; count < agents.length; count += 1) {
    for (const [id, word] of looks.colorWords(agents.slice(0, count))) assert.equal(word, colors.get(id), id);
  }
  const chosen = looks.colorWords([{ id: "a", color: "slate" }, { id: "b", color: "slate" }, { id: "c", color: "nothing" }]);
  assert.deepEqual([chosen.get("a"), chosen.get("b")], ["slate", "slate"]);
  assert(NAMES.includes(`look-${chosen.get("c")}`));
  // Every face is used before one comes twice.
  const small = { faces: [first, second] };
  const crowd = [...looks.faceWords(agents.slice(0, 5), small).values()];
  assert.equal(crowd.length, 5);
  assert.equal(new Set(crowd.slice(0, 2)).size, 2);
  assert(crowd.every(word => small.faces.includes(word)));
}

// Which picture each room gets, from the choices of the person in the order of the list.
async function checkRooms() {
  const { looks, current } = await openTab(memoryStorage());
  const look = current();
  const [house, table, lamp, plant] = look.rooms;
  assert.deepEqual([house, table, lamp, plant], ["house", "table", "lamp", "plant"]);
  const cases = [
    ["in the order of the look", [null, null, null], look, [house, table, lamp]],
    ["a choice stays, and nobody else gets it", [null, house, null], look, [table, house, lamp]],
    ["one choice twice", [plant, plant], look, [plant, house]],
    ["a word that no picture has", ["castle", look.faces[0]], look, [house, table]],
    ["a look without pictures", [null, house], { faces: look.faces }, ["blank", "blank"]],
    ["no look", [null], null, ["blank"]],
  ];
  for (const [why, faces, from, expected] of cases) {
    const words = looks.roomPictures(faces.map((face, index) => ({ id: `room-${index}`, face })), from);
    assert.deepEqual(faces.map((_, index) => words.get(`room-${index}`).face), expected, why);
  }
  const many = [...looks.roomPictures(Array.from({ length: look.rooms.length + 1 }, (_, index) => ({ id: `room-${index}` })), look).values()];
  assert.equal(new Set(many.map(({ face }) => face)).size, look.rooms.length, "every picture is used before one comes twice");
  assert(many.every(({ face }) => look.rooms.includes(face)));
}

(async () => {
  try {
    const { LOOKS, DEFAULT_LOOK, LOOK_KEY } = await import(pathToFileURL(modulePath("looks.js")).href);
    assert.deepEqual([...LOOKS].sort(), folders, "the list of looks.js is the look folders");
    assert(LOOKS.includes(DEFAULT_LOOK));
    for (const name of folders) await checkFolder(name);

    // Only looks.js, look-start.js and the one link in the head know a look by its name.
    for (const { name: file } of assets) {
      if (file === "looks.js" || file.startsWith("look-") || file.startsWith("vendor/") || file.endsWith(".png")) continue;
      const text = file === "index.html" ? read(file).replace(HEAD_LINK, "") : read(file);
      for (const name of folders) assert(!text.toLowerCase().includes(name), `${file} names the look ${name}`);
    }
    await checkHead({ DEFAULT_LOOK, LOOK_KEY });
    await checkStart({ DEFAULT_LOOK, LOOK_KEY });
    await checkChoice();
    await checkFaces();
    await checkRooms();
    console.log("Each look stays in its folder and is readable; the page works with it, with another and with none.");
  } finally {
    for (const folder of copies) fs.rmSync(folder, { recursive: true, force: true });
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
