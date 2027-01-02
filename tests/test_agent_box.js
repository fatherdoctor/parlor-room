const assert = require("node:assert/strict");
const vm = require("node:vm");
const { moduleScript } = require("./web_source.js");

function element() {
  return {
    dataset: {}, style: {}, children: [], setAttribute() {},
    append(...nodes) { this.children.push(...nodes); },
    replaceChildren(...nodes) { this.children = nodes; },
  };
}

function page(scenario) {
  const id = "rivet";
  const session = { id, send: true };
  const mark = "a".repeat(32);
  const upload = "b".repeat(32);
  const original = new Blob(["picture"], { type: "image/png" });
  const picture = { file: scenario.remote ? null : original, id: upload };
  const state = {
    id, generation: "current", connection: "connected",
    draftPictures: scenario.full ? Array(4).fill(picture) : [],
    outbox: [{ mark, text: scenario.unplaced, pictures: [picture], before: [] }],
  };
  const composer = { value: "my own draft" };
  const look = { text: "terminal draft", pictures: scenario.pictures ?? 0, fingerprint: "seen", clear: true };
  if (scenario.matched) look.submission = mark;
  if (scenario.masked) Object.assign(look, { text: undefined, masked: true });
  const sent = [];
  let strip, previews = 0;
  const form = { before(node) { strip = node; } };
  const env = {
    document: { createElement: element, getElementById: name => name === "composer" ? form : strip },
    message: composer, URLSearchParams, getState: () => ({ activeId: id }),
    newPictureId: () => mark, browserSession: () => null, answered: answer => answer,
    PictureCanvas() {}, html() {}, render: pictures => { previews += pictures.length; },
    confirm: () => scenario.confirm === true,
    fetch: async url => {
      assert.equal(new URL(url, "http://example.test").searchParams.get("session"), id);
      return new Response(scenario.expired ? null : original, { status: scenario.expired ? 410 : 200 });
    },
    async request(url, body) {
      assert.equal(url, "/api/control");
      sent.push({ action: body.action, draft: composer.value, count: state.draftPictures.length, mark: body.token });
      if (body.action === "box_look") return { box: look };
      if (body.action === "box_clear" && scenario.unconfirmed) throw { status: 503 };
      return { box: { aside: body.action === "box_clear", fingerprint: "saved" } };
    },
  };
  vm.runInNewContext(moduleScript("messages/ui-outbox.js"), env);
  const redraw = () => env.drawAgentBox(session, state, redraw);
  // What the stream does with a snapshot of a gate that takes a message.
  const snapshot = fields => {
    state.status = "Connected";
    env.restoreOutbox(state, { status: "Connected", send: true, ...fields });
    redraw();
  };
  snapshot({ box: true });
  return {
    sent, state, composer, snapshot, strip: () => strip, previews: () => previews,
    buttons: () => strip.children.at(-1).children.filter(node => typeof node === "object"),
    async press(index) {
      const button = this.buttons()[index];
      assert.ok(button);
      if (!button.disabled) button.onclick();
      do await new Promise(resolve => setImmediate(resolve)); while (state.agentBox?.busy);
    },
  };
}

(async () => {
  const waiting = page({});
  assert.equal(waiting.strip().hidden, false);
  assert.deepEqual(waiting.buttons().map(button => button.textContent), ["Look", "Take", "Clear"]);
  waiting.snapshot({});
  assert.equal(waiting.strip().hidden, true);
  assert.equal(waiting.strip().children.length, 0);

  const opened = page({});
  await opened.press(0);
  opened.snapshot({});
  assert.equal(opened.strip().hidden, false);
  assert.ok(opened.strip().children.some(node => node.textContent === "terminal draft"));
  await opened.press(2);
  assert.equal(opened.strip().hidden, true);

  for (const scenario of [
    { name: "take text", take: true },
    { name: "take a local picture", pictures: 1, matched: true, take: true },
    { name: "take the text that never reached the box", pictures: 1, matched: true, take: true, unplaced: "its text" },
    { name: "take an original from the upload", pictures: 1, matched: true, remote: true, take: true },
    { name: "keep the copy if the clear is unconfirmed", pictures: 1, matched: true, take: true, unconfirmed: true },
    { name: "preserve a picture without evidence", pictures: 1 },
    { name: "preserve a picture with an expired upload", pictures: 1, matched: true, remote: true, expired: true },
    { name: "preserve the source when the composer is full", pictures: 1, matched: true, full: true },
    { name: "preserve masked text", masked: true },
    { name: "discard a picture with confirmation", pictures: 1, confirm: true },
    { name: "restore the draft saved by a clear", restore: true },
  ]) {
    const result = page(scenario);
    await result.press(0);
    assert.deepEqual(result.sent.map(call => call.action), ["box_look"], scenario.name);
    assert.equal(Boolean(result.previews()), Boolean(scenario.matched && !scenario.expired), scenario.name);
    assert.equal(result.composer.value, "my own draft", scenario.name);
    if (scenario.restore) {
      await result.press(1);
      await result.press(0);
      assert.deepEqual(result.sent.slice(1).map(call => [call.action, call.mark]),
        [["box_clear", "seen"], ["box_restore", "saved"]], scenario.name);
    } else {
      await result.press(0);
      const expected = ["my own draft", scenario.unplaced, scenario.take && "terminal draft"].filter(Boolean).join("\n");
      assert.equal(result.composer.value, expected, scenario.name);
      assert.equal(result.sent.length, scenario.take || scenario.confirm ? 2 : 1, scenario.name);
      if (result.sent.length === 2) {
        const clear = result.sent[1];
        assert.deepEqual([clear.action, clear.mark, clear.draft, clear.count],
          ["box_clear", "seen", expected, scenario.take ? scenario.pictures ?? 0 : 0], scenario.name);
      }
    }
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
