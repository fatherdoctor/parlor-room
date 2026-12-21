// The page store (core/store.js): one writer per slice, state that is never changed in place, and page modules
// whose imports run one way.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { pathToFileURL } = require("node:url");

const web = path.join(__dirname, "../parlor_room/web");

// Every page file that `entry` loads, with the files each one imports (static and dynamic).
function importGraph(entry) {
  const graph = new Map();
  const visit = file => {
    if (graph.has(file)) return;
    const text = fs.readFileSync(file, "utf8");
    const named = [
      ...text.matchAll(/^import\s+(?:[^;"]*?\sfrom\s+)?"([^"]+)";$/gm),
      ...text.matchAll(/\bimport\("([^"]+)"\)/g),
    ].map(([, name]) => path.resolve(path.dirname(file), name));
    graph.set(file, named);
    named.forEach(visit);
  };
  visit(entry);
  return graph;
}

// The first chain of imports that returns to its start, or null.
function importCycle(graph) {
  const done = new Set();
  const chain = [];
  const walk = file => {
    if (chain.includes(file)) return [...chain.slice(chain.indexOf(file)), file];
    if (done.has(file)) return null;
    chain.push(file);
    for (const next of graph.get(file)) {
      const cycle = walk(next);
      if (cycle) return cycle;
    }
    chain.pop();
    done.add(file);
    return null;
  };
  for (const file of graph.keys()) {
    const cycle = walk(file);
    if (cycle) return cycle.map(name => path.relative(web, name));
  }
  return null;
}

(async () => {
  const store = await import(pathToFileURL(path.join(web, "core/store.js")).href);

  // A slice holds its first value, and only the writer that createSlice returned changes it.
  const empty = store.getState();
  const guests = store.createSlice("guests", ["Mara"]);
  assert.deepEqual(Object.keys(guests), ["update"]);
  assert.deepEqual(store.getState().guests, ["Mara"]);
  assert.deepEqual(empty, {}, "the earlier state object stays as it was");

  // A second slice of one name throws, whatever value it brings, and leaves the first one alone.
  assert.throws(() => store.createSlice("guests", []), /"guests"/);
  assert.throws(() => store.createSlice("guests", ["Mara"]), Error);
  assert.deepEqual(store.getState().guests, ["Mara"]);
  assert.throws(() => store.createSlice("", 1), TypeError);
  assert.throws(() => store.createSlice(undefined, 1), TypeError);

  // A write makes a new state object and never changes one in place.
  const before = store.getState();
  guests.update(list => [...list, "Tobin"]);
  const after = store.getState();
  assert.notEqual(after, before);
  assert.deepEqual(before.guests, ["Mara"]);
  assert.deepEqual(after.guests, ["Mara", "Tobin"]);
  assert.throws(() => { "use strict"; after.guests = []; }, TypeError, "the state object is frozen");
  assert.throws(() => { "use strict"; after.other = 1; }, TypeError);

  // Slices are separate: a write to one keeps the value of the other.
  const table = store.createSlice("table", { seats: 4 });
  const seats = store.getState().table;
  guests.update(list => list.slice(1));
  assert.equal(store.getState().table, seats);
  assert.deepEqual(store.getState().guests, ["Tobin"]);
  // A name that an object already answers to is still a free slice name.
  store.createSlice("toString", "kept");
  assert.equal(store.getState().toString, "kept");
  assert.throws(() => store.createSlice("toString", "again"), Error);

  // A subscriber hears each write with the new state, a new slice included, and nothing after it stops.
  const heard = [];
  const stop = store.subscribe(state => heard.push(state));
  table.update(value => ({ ...value, seats: 6 }));
  assert.equal(heard.length, 1);
  assert.equal(heard[0], store.getState());
  assert.equal(heard[0].table.seats, 6);
  table.update(value => value);
  assert.equal(heard.length, 1, "the same value wakes nobody");
  store.createSlice("menu", null);
  assert.equal(heard.length, 2);
  assert.equal(heard[1].menu, null);
  stop();
  table.update(() => ({ seats: 2 }));
  assert.equal(heard.length, 2);
  assert.equal(store.getState().table.seats, 2);

  assert.equal(typeof store.useStore, "function");

  // Imports run one way: no page file is reached again from a file it imports.
  const graph = importGraph(path.join(web, "app.js"));
  assert.ok(graph.has(path.join(web, "core/store.js")), "the page loads the store");
  assert.equal(importCycle(graph), null, "page modules must not import in a circle");
  // The check itself finds a circle when there is one.
  assert.deepEqual(importCycle(new Map([[path.join(web, "a.js"), [path.join(web, "b.js")]],
    [path.join(web, "b.js"), [path.join(web, "a.js")]]])), ["a.js", "b.js", "a.js"]);

  // Each slice of the page has one owner: no two createSlice calls in the page files share a name.
  const created = [...graph.keys()].flatMap(file =>
    Array.from(fs.readFileSync(file, "utf8").matchAll(/\bcreateSlice\("([^"]+)"/g), ([, name]) => name));
  assert.ok(created.includes("sessions") && created.includes("chats"), "the session state lives in slices");
  assert.equal(new Set(created).size, created.length, `a slice is created twice: ${created}`);

  console.log("The store gives each slice one writer, never changes state in place, and page imports run one way.");
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
