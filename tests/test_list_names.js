// The icon and the names of each agent in the chat list (sessions/names.js): the same face and color as in the room, the
// faces of the agents outside a room, and the name of the person's own. test_names_browser.js has the page.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { web } = require("./web_source.js");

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

    // The same face and color as useMembers in room-feed/members.js gives in the room.
    const seen = members.map(({ id, look: color, face }) => ({ id, role: "agent", color, face }));
    const [faces, colors] = [faceWords(seen, look), colorWords(seen)];
    const { byEntry, all } = listAgents(entries, look);
    for (const id of ["rivet", "moss", "scout"]) {
      assert.deepEqual([byEntry.get(id).face, byEntry.get(id).color], [faces.get(id), colors.get(id)], id);
    }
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
    // A direct room alone shows its member as that room does: worked out without the others.
    const alone = { ...solo, members: [plain("tern")] };
    assert.equal(listAgents([alone, ...entries], look).byEntry.get("solo").face,
      faceWords([{ id: "tern", role: "agent" }], look).get("tern"));

    // No look, and a room that the server could not read: a row without a drawing, and no failure.
    assert.equal(listAgents(entries, null).byEntry.get("rivet").face, "blank");
    assert.equal(listAgents([row("rivet"), { ...desk, members: undefined }], look).byEntry.has("rivet"), true);
  } finally {
    fs.rmSync(folder, { recursive: true });
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
