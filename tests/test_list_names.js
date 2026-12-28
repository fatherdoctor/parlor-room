// The icon and the names of each agent in the chat list (sessions/names.js): the same face and color as in the room, the
// faces of the agents outside a room, the name of the person's own, and the two arrows and the menu entry that keep a chat
// of another computer out. test_names_browser.js has the page.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const vm = require("node:vm");
const { pathToFileURL } = require("node:url");
const { moduleScript, web } = require("./web_source.js");

async function main() {
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), "parlor-room-names-"));
  try {
    fs.cpSync(web, folder, { recursive: true });
    fs.writeFileSync(path.join(folder, "package.json"), '{"type": "module"}');
    const element = { append() {}, addEventListener() {}, querySelector: () => null };
    globalThis.document = { getElementById: () => element, querySelector: () => null, createElement: () => element,
      addEventListener() {}, documentElement: { dataset: {} } };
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

    // The two arrows of the dialog and the entry of the menu keep a chat of another computer out: the server holds no such
    // chat, so it answers `unknown_chat` to a name, a hide or a move of it.
    const { createSlice } = await load("core/store.js");
    const { NameEntry } = await load("sessions/names.js");
    const { adjacentMove } = await load("sessions/arrange.js");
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

    // The arrows of the dialog move a row among the local rows alone, and never name a chat of another computer. The
    // component reads the list from the store, so it runs on stand-ins here; the pair is [the row, the row before the one
    // it goes to], and a disabled arrow calls nothing.
    const moved = [], order = [row("rivet"), row("moss"), remote];
    const box = vm.createContext({
      adjacentMove, html: markup, connectPictures() {}, createSlice: () => ({ update() {} }),
      upcalls: () => ({ chatNamed() {}, moveChat: (chat, before) => moved.push([chat, before]) }),
      useStore: select => select({ sessions: order, "ui.orderNotice": { text: "", failed: false } }),
    });
    vm.runInContext(moduleScript("sessions/names.js"), box);
    const arrows = id => {
      const tree = box.MoveButtons({ id });
      return (Array.isArray(tree) ? tree : [tree]).filter(node => node?.type === "button");
    };
    for (const [id, label, disabled, pair] of [
      ["rivet", "Move up", "true", null], ["rivet", "Move down", "false", ["rivet", null]],
      ["moss", "Move up", "false", ["moss", "rivet"]], ["moss", "Move down", "true", null],
    ]) {
      const button = arrows(id).find(node => node.props.children === label);
      assert(button, `${id}: the dialog has a button of ${label}`);
      assert.equal(button.props["aria-disabled"], disabled, `${id}: ${label}`);
      button.props.onClick();
      assert.deepEqual(moved.splice(0), pair ? [pair] : [], `${id}: ${label}`);
    }
  } finally {
    fs.rmSync(folder, { recursive: true });
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
