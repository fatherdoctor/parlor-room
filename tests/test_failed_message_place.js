// A message that failed ("Not sent" or "Not sure it arrived") keeps its place in the chat, and a message on its way stands at
// the end. The page and its small DOM come from tests/test_delivery_marks.js, and no browser is needed.
const assert = require("node:assert/strict");
const { test } = require("node:test");

const { openPage, reply, said } = require("./test_delivery_marks.js");

const SAVED = "parlor-room:outbox:example";
const step = (id, extra = {}) => ({ ...said(id, "Output"), role: "system", kind: "tool", summary: "Read", call_id: id, ...extra });
const later = (item, seconds) => ({ ...item, timestamp: Math.floor(Date.now() / 1000) + seconds });

test("messages that failed keep their place and their order when the chat goes on, also after a reload", async () => {
  const storage = new Map();
  const page = openPage(storage);
  const before = said("u0", "Before");
  page.snapshot({ events: [before] });
  await page.send("Refused", { status: 409 });
  await page.send("Lost", { status: 503 });
  const events = [before, reply("a1", "One"), said("u1", "Two"), reply("a2", "Three")];
  page.snapshot({ events: events.slice(0, 2) });
  page.snapshot({ events });
  const order = ["Before", "Refused", "Lost", "One", "Two", "Three"];
  assert.deepEqual(page.layout(), order);
  const reloaded = openPage(storage);
  reloaded.snapshot({ events });
  assert.deepEqual(reloaded.layout(), order);

  // The entry before them is not loaded, so the times say where they stand.
  page.snapshot({ events: [later(reply("a0", "Old"), -600), later(reply("a3", "New"), 600)] });
  assert.deepEqual(page.layout(), ["Old", "Refused", "Lost", "New"]);
});

test("an outbox that the previous page saved still loads, and the times give its messages their place", async () => {
  for (const missing of [["after"], ["after", "at"]]) {
    const storage = new Map();
    const page = openPage(storage);
    const before = later(said("u0", "Before"), -600);
    page.snapshot({ events: [before] });
    await page.send("Refused", { status: 409 });
    await page.send("Lost", { status: 503 });
    const copies = JSON.parse(storage.get(SAVED));
    for (const copy of copies) for (const key of missing) delete copy[key];
    storage.set(SAVED, JSON.stringify(copies));

    const reloaded = openPage(storage);
    reloaded.snapshot({ events: [before] });
    reloaded.snapshot({ events: [before, later(reply("a1", "New"), 600)] });
    assert.deepEqual(reloaded.marks(), [["Before", null], ["Refused", "Not sent"], ["Lost", "Not sure"], ["New", null]],
      `without ${missing.join(" and ")}`);
  }
});

test("a message that fails between the steps of the agent cuts their line in two, and new steps join the last one", async () => {
  const page = openPage();
  const events = [said("u0", "Look"), step("s1"), step("s2")];
  page.snapshot({ events });
  page.press("Wait");
  events.push(step("s3"));
  page.snapshot({ events });
  assert.deepEqual(page.layout(), ["Look", "Ran 3 tools", "Wait"], "on its way it stands at the end");
  await page.answer({ status: 409 });
  assert.deepEqual(page.layout(), ["Look", "Ran 2 tools", "Wait", "Ran 1 tool"]);
  events.push(step("s4"));
  page.snapshot({ events });
  assert.deepEqual(page.layout(), ["Look", "Ran 2 tools", "Wait", "Ran 2 tools"]);
  events.push(reply("a1", "Done"));
  page.snapshot({ events });
  assert.deepEqual(page.layout(), ["Look", "Ran 2 tools", "Wait", "Ran 2 tools", "Done"]);
});

test("sent again, a message is a new one at the end, and an uncertain one whose entry comes late is that entry", async () => {
  const page = openPage();
  const events = [said("u0", "Before")];
  page.snapshot({ events });
  await page.send("Refused", { status: 409 });
  await page.send("Lost", { status: 503 });
  const { mark } = page.state.outbox[1];
  events.push(reply("a1", "One"));
  page.snapshot({ events });
  page.env.sendAgain(page.state, page.state.outbox[0]);
  await page.answer({ ok: true, delivery: "confirmed" });
  assert.deepEqual(page.marks(), [["Before", null], ["Lost", "Not sure"], ["One", null], ["Refused", "Received"]]);
  events.push(said("u1", "Lost"));
  page.snapshot({ events, sent_as: { u1: mark } });
  assert.deepEqual(page.marks(), [["Before", null], ["One", null], ["Lost", "Received"], ["Refused", "Received"]]);
});

test("the diff of a turn stays below its own reply when a message that failed stands above it", async () => {
  const storage = new Map();
  const page = openPage(storage);
  const before = said("u0", "Before");
  page.snapshot({ events: [before] });
  await page.send("Refused", { status: 409 });
  const events = [before, { ...said("u1", "Change it"), turn_boundary: true }, step("c1", { summary: "Edit" }),
    step("c1-result", { call_id: "c1", tool_result: true, changes: [{ path: "a.js", added: 4, removed: 0 }] }),
    reply("a1", "Changed"), reply("a2", "Done")];
  const order = ["Before", "Refused", "Change it", "Ran 1 tool", "Changed", "Done", "Diff +4"];
  page.snapshot({ events });
  assert.deepEqual(page.layout(), order);
  const reloaded = openPage(storage);
  reloaded.snapshot({ events });
  assert.deepEqual(reloaded.layout(), order, "after a reload");
});
