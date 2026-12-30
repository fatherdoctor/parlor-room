// The icon and the names of each agent in the chat list (sessions/names.js): the same face and color as in the room, the
// faces of the agents outside a room, the name of the person's own, the naming that offers no moves, and the menu entry
// that keeps a chat of another computer out. test_names_browser.js has the page.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const vm = require("node:vm");
const { pathToFileURL } = require("node:url");
const { moduleScript, web } = require("./web_source.js");
const { FakeNode, fakeDocument, settle } = require("./test_device_prefs.js");

async function main() {
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), "parlor-room-names-"));
  try {
    fs.cpSync(web, folder, { recursive: true });
    fs.writeFileSync(path.join(folder, "package.json"), '{"type": "module"}');
    const element = { append() {}, addEventListener() {}, querySelector: () => null };
    globalThis.document = { getElementById: () => element, querySelector: () => null, createElement: () => element,
      addEventListener() {}, documentElement: { dataset: {} } };
    // Preact reads this once when the vendor module loads: without it, the draw and the effects wait for a 100ms timer
    // that settle() would miss. test_device_prefs.js does the same before it loads a tab.
    globalThis.requestAnimationFrame ??= callback => setTimeout(callback, 0);
    globalThis.cancelAnimationFrame ??= clearTimeout;
    const load = name => import(pathToFileURL(path.join(folder, name)).href);
    const { listAgents } = await load("sessions/names.js");
    const { faceWords, colorWords } = await load("looks.js");
    const { default: look } = await load("look-clubhouse/look.js");

    const plain = id => ({ id, session: id, look: null, face: null });
    // `name` is the name in the room, and `given.name` the formal name of the list.
    const members = [plain("rivet"), { ...plain("moss"), look: "rose", face: "owl", name: "Mossy" }, plain("scout"),
      { ...plain("clerk"), session: null }];
    const row = (id, extra = {}) => ({ id, label: id.toUpperCase(), standard: id.toUpperCase(), kind: "session", given: null, ...extra });
    const desk = { id: "desk", label: "Desk", kind: "room", form: "group", members };
    const entries = [row("rivet"), row("moss", { label: "Reviewer", given: { name: "Reviewer" } }), row("scout"),
      row("quill"), row("kite", { given: { face: "frog", look: "amber" } }), desk];

    // The same face and color as useMembers in room-feed/members.js gives in the room; moss's chosen rose keeps rivet off rose.
    const seen = members.map(({ id, look: color, face }) => ({ id, role: "agent", color, face }));
    const [faces, colors] = [faceWords(seen, look), colorWords(seen)];
    const { byEntry, all } = listAgents(entries, look);
    for (const id of ["rivet", "moss", "scout"]) assert.equal(byEntry.get(id).face, faces.get(id), id);
    assert.deepEqual([byEntry.get("moss").color, byEntry.get("scout").color], ["rose", colors.get("scout")]);
    assert.notEqual(byEntry.get("rivet").color, "rose");
    assert.equal(byEntry.get("moss").face, "owl");
    // An agent outside the rooms has its own choice, and nobody shares a face.
    assert.deepEqual([byEntry.get("kite").face, byEntry.get("kite").color], ["frog", "amber"]);
    assert.equal(new Set(all.map(agent => agent.face)).size, 6);
    assert.deepEqual(all.map(agent => agent.id).sort(), ["clerk", "kite", "moss", "quill", "rivet", "scout"]);
    // `listName` is the formal name of the list, `profile.name` is the chat name from its rooms, and `label` is the
    // configuration label. A room of several is no agent.
    assert.deepEqual([byEntry.get("moss").listName, byEntry.get("moss").profile.name, byEntry.get("moss").label],
      ["Reviewer", "Mossy", "MOSS"]);
    assert.deepEqual([byEntry.get("rivet").listName, byEntry.get("rivet").profile.name], [null, null]);
    assert.equal(byEntry.has("desk"), false);

    // A row that comes or goes outside the rooms changes no face of a room.
    const fewer = listAgents([entries[0], desk], look).byEntry.get("rivet");
    assert.equal(fewer.face, faces.get("rivet"));

    // The open room is newer than the list.
    const live = { id: "desk", members: members.map(member => member.id === "rivet" ? { ...member, face: "wizard" } : member) };
    assert.equal(listAgents(entries, look, live).byEntry.get("rivet").face, "wizard");

    // One source of truth: room-feed/members.js works out the faces that the list draws, so useMembers takes them from the
    // same place, and a member of two rooms has one face in both.
    const { agentLooks } = await load("room-feed/members.js");
    const { found } = agentLooks(entries, look, live);
    for (const id of ["rivet", "moss", "scout"]) {
      const drawn = listAgents(entries, look, live).byEntry.get(id);
      assert.deepEqual([found.get(id).face, found.get(id).color], [drawn.face, drawn.color], id);
    }

    // A direct room stands for its one member, also when the member is in the group room too, and it has both names: the
    // formal one of its row, and the name of the member in the room.
    const solo = { id: "solo", label: "Solo", standard: "Solo", kind: "room", form: "direct", given: { name: "Night shift" }, members: [members[1]] };
    const withSolo = listAgents([solo, ...entries], look).byEntry;
    assert.deepEqual([withSolo.get("solo").id, withSolo.get("solo").face, withSolo.get("solo").listName,
      withSolo.get("solo").profile.name], ["moss", "owl", "Night shift", "Mossy"]);
    // All rooms and sessions share one pass, so colliding standard-face IDs across rooms still get distinct faces and the
    // list and the room agree on every member.
    assert.equal(new Set(["rivet", "fern", "rook"].map(id => faceWords([{ id, role: "agent" }], look).get(id))).size, 1);
    const alone = { ...solo, members: [plain("fern")] };
    assert.notEqual(listAgents([alone, ...entries], look).byEntry.get("solo").face, byEntry.get("rivet").face);
    const hall = { id: "hall", label: "Hall", kind: "room", form: "group", members: [plain("rivet"), plain("fern")] };
    const yard = { id: "yard", label: "Yard", kind: "room", form: "group", members: [plain("fern"), plain("rook")] };
    const shared = [row("rivet"), row("fern"), row("rook"), hall, yard];
    const sharedList = listAgents(shared, look).byEntry;
    const sharedRoom = agentLooks(shared, look).found;
    assert.equal(new Set(["rivet", "fern", "rook"].map(id => sharedList.get(id).face)).size, 3);
    for (const id of ["rivet", "fern", "rook"]) {
      assert.deepEqual([sharedRoom.get(id).face, sharedRoom.get(id).color], [sharedList.get(id).face, sharedList.get(id).color], id);
    }

    // A chosen face or color in any room wins over an automatic hash in another room, regardless of room order.
    const roomA = { id: "room-a", label: "Room A", kind: "room", form: "group", members: [plain("hazel")] };
    const roomB = { id: "room-b", label: "Room B", kind: "room", form: "group",
      members: [{ ...plain("wren"), face: "cap", look: "rose" }] };
    assert.deepEqual([agentLooks([roomA], look).found.get("hazel").face, agentLooks([roomA], look).found.get("hazel").color],
      ["cap", "rose"]);
    for (const order of [[roomA, roomB], [roomB, roomA]]) {
      const picked = agentLooks(order, look).found;
      assert.deepEqual([picked.get("wren").face, picked.get("wren").color], ["cap", "rose"]);
      assert.notEqual(picked.get("hazel").face, "cap");
      assert.notEqual(picked.get("hazel").color, "rose");
    }

    // When more than 15 agents exhaust Clubhouse's automatic faces site-wide, no face appears twice in the same room.
    const threeRooms = [
      Array.from({ length: 6 }, (_, index) => plain(`agent-${index}`)),
      Array.from({ length: 6 }, (_, index) => plain(`agent-${6 + index}`)),
      ["agent-12", "agent-13", "agent-14", "rivet", "fern", "rook"].map(plain),
    ].map((group, index) => ({ id: `wing-${index}`, label: `Wing ${index}`, kind: "room", form: "group", members: group }));
    const crowded = agentLooks(threeRooms, look).found;
    for (const wing of threeRooms) {
      assert.equal(new Set(wing.members.map(({ id }) => crowded.get(id).face)).size, 6, wing.id);
    }

    // No look, and a room that the server could not read: a row without a drawing, and no failure.
    assert.equal(listAgents(entries, null).byEntry.get("rivet").face, "blank");
    assert.equal(listAgents([row("rivet"), { ...desk, members: undefined }], look).byEntry.has("rivet"), true);

    // The entry of the menu keeps a chat of another computer out: the server holds no such chat, so it answers
    // `unknown_chat` to a name of it.
    const { createSlice } = await load("core/store.js");
    const { NameEntry } = await load("sessions/names.js");
    const { html: markup } = await load("vendor/preact-htm.js");
    const remote = { ...row("pebble"), host: { id: "h1", label: "Bench", state: "connected" } };
    createSlice("sessions", [row("rivet"), row("moss"), remote, solo, desk]);
    const open = createSlice("activeId", null);
    // The text of what a component answers: one node, a line of them, a word, or nothing at all.
    const words = node => node == null ? "" : typeof node === "string" ? node
      : Array.isArray(node) ? node.map(words).join("") : String(node.props?.children ?? "");
    for (const [id, shown] of [["rivet", "Name and icon"], ["solo", "Name and icon"], ["pebble", ""],
      ["desk", ""], [null, ""]]) {
      open.update(() => id);
      const answer = NameEntry();
      assert.equal(words(answer), shown, `${id ?? "no chat"}: what the menu offers`);
    }

    // Naming keeps its way and offers no moves: the dialog of the list saves the name and the icon, and never writes an
    // order. One table of like cases: the values that changed, the body of the request, and the patch the list shows at
    // once. The file runs on stand-ins here, and asks the list only to be named.
    const sent = [], named = [];
    // The vm makes its own objects, and a strict comparison refuses two of them when only the realm differs. JSON
    // reads each recorded value back as a plain object of this realm before the comparison.
    const plainCopy = value => JSON.parse(JSON.stringify(value));
    const box = vm.createContext({
      html: markup, connectPictures() {}, createSlice: () => ({ update() {} }),
      upcalls: (...names) => Object.fromEntries(names.map(name => [name, (...args) => named.push([name, args])])),
      useStore: () => null,
      request: async (url, body) => { sent.push([url, body]); return { given: { name: body.name ?? null }, agent: body.chat }; },
    });
    vm.runInContext(moduleScript("sessions/names.js"), box);
    assert.equal(box.MoveButtons, undefined, "the dialog holds no move buttons");
    for (const [values, body, patch] of [
      [{ list_name: "Riveter" }, { chat: "rivet", name: "Riveter" }, {}],
      [{ name: "Rivet at work" }, { chat: "rivet", room_name: "Rivet at work" }, { room_name: "Rivet at work" }],
      [{ look: "rose", face: "owl" }, { chat: "rivet", look: "rose", face: "owl" }, { look: "rose", face: "owl" }],
      [{ list_name: "Riveter", face: "owl" }, { chat: "rivet", name: "Riveter", face: "owl" }, { face: "owl" }],
    ]) {
      const answer = await box.nameAgent("rivet", values);
      assert.deepEqual(plainCopy(sent.at(-1)), ["/api/settings/chat", body]);
      assert.deepEqual(plainCopy(named.at(-1)), ["chatNamed", ["rivet", patch, answer]]);
    }
    // No move leaves the file: the list is asked only to be named, and no order is ever written.
    assert.deepEqual([...new Set(named.map(([name]) => name))], ["chatNamed"]);
    assert.deepEqual(sent.filter(([url]) => !url.endsWith("/api/settings/chat")), []);

    // The dialog that opens for a row of the list draws through the real modules and the real renderer: the shared
    // RenameDialog with the name and the icon, no move buttons, and Save writes the name and asks the list, never an order.
    const doc = fakeDocument([]);
    doc.head = new FakeNode("head");
    doc.documentElement.append(doc.head);
    // A real input and a real form own these handler properties, so Preact binds "input" and "submit" as in a page.
    FakeNode.prototype.oninput ??= null;
    FakeNode.prototype.onsubmit ??= null;
    FakeNode.prototype.close ??= function close() { this.open = false; };
    // The dialog looks for the chosen face, else the first button, and for the part a refusal names. No look offers
    // faces here, so the chosen-face search finds nothing and the first button takes the focus.
    FakeNode.prototype.querySelector = function (selector) {
      if (selector === "button") return this.all(node => node.localName === "button")[0] ?? null;
      const part = /^\[data-part="([^"]*)"\]$/.exec(selector);
      return part ? this.all(node => node.getAttribute("data-part") === part[1])[0] ?? null : null;
    };
    globalThis.document = doc;
    const askedByDialog = [], namedByDialog = [];
    globalThis.fetch = async (url, options) => {
      askedByDialog.push([url, JSON.parse(options.body)]);
      return { ok: true, status: 200, json: async () => ({ given: { name: "Riveter" }, agent: "rivet" }) };
    };
    const { answerUpcalls } = await load("core/legacy-dom.js");
    answerUpcalls({ chatNamed: (...args) => namedByDialog.push(args) });
    const { openNames } = await load("sessions/names.js");
    // A press that bubbles, with what a form event needs.
    const press = (node, type) => {
      const event = { type, detail: 1, target: node, currentTarget: node, preventDefault() {}, stopPropagation() {} };
      for (let up = node; up; up = up.parentNode) for (const callback of up.listeners[type] ?? []) callback.call(up, event);
    };
    // The right decides whether a dialog stands: it opens for an owner, and when the right goes, the dialog's own
    // effect sends the row back, so giving the right again does not open it by itself.
    const { setMe } = await load("core/me.js");
    openNames("rivet");
    await settle();
    assert.equal(doc.all(node => node.localName === "dialog").length, 1, "the dialog opens for an owner");
    setMe({ account: null, label: "", role: "member", capabilities: ["read", "write"], mail: [], devices: [] });
    await settle();
    assert.equal(doc.all(node => node.localName === "dialog").length, 0, "the right gone, the dialog closes");
    setMe({ account: null, label: "", role: "owner", capabilities: ["read", "write", "administer"], mail: [], devices: [] });
    await settle();
    assert.equal(doc.all(node => node.localName === "dialog").length, 0, "the right back, the row stays sent back");
    openNames("rivet");
    await settle();
    const dialogs = doc.all(node => node.localName === "dialog");
    assert.equal(dialogs.length, 1, "one dialog opens for the row");
    const dialog = dialogs[0];
    assert.equal(dialog.open, true, "the dialog is open");
    assert.equal(doc.getElementById("rename-title").textContent, "Name and icon of RIVET", "the title names the row");
    // Naming offers no moves: no arrow stands in the dialog, and nothing of the old order controls is left.
    const moves = ["Move up", "Move down"];
    // A control that moves the order can name itself in its text, in its accessible name, or in its tool tip; the check
    // reads all three, so a move that comes back under another naming turns this red.
    const offers = dialog.all(node => node.localName === "button"
      && (moves.includes(node.textContent) || moves.includes(node.getAttribute("aria-label"))
        || moves.includes(node.getAttribute("title"))));
    assert.deepEqual(offers.map(node => node.textContent), []);
    assert.equal(dialog.all(node => (node.getAttribute("class") ?? "").split(" ").includes("order-actions")).length, 0);
    const dialogButtons = dialog.all(node => node.localName === "button").map(node => node.textContent);
    assert(dialogButtons.includes("Cancel") && dialogButtons.includes("Save"), "the dialog keeps Cancel and Save");
    // Save sends the changed name, asks the list to show the answer, and writes no order.
    const listName = doc.getElementById("rename-list-name");
    listName.value = "Riveter";
    press(listName, "input");
    await settle();
    press(doc.all(node => node.localName === "form")[0], "submit");
    await settle();
    assert.deepEqual(askedByDialog, [["/api/settings/chat", { chat: "rivet", name: "Riveter" }]], "the name is saved");
    assert.deepEqual(namedByDialog, [["rivet", {}, { given: { name: "Riveter" }, agent: "rivet" }]], "the list is asked");
    assert.deepEqual(askedByDialog.filter(([url]) => !url.endsWith("/api/settings/chat")), [], "no order is written");
    assert.equal(dialog.open, false, "the dialog closes after the save");
    // The stand-in patches belong to this block. Give them back, so a block added after it does not inherit them.
    delete FakeNode.prototype.oninput;
    delete FakeNode.prototype.onsubmit;
    delete FakeNode.prototype.close;
    delete FakeNode.prototype.querySelector;
  } finally {
    fs.rmSync(folder, { recursive: true });
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
