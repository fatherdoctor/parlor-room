const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");
const { declarations, web } = require("./web_source.js");
const source = fs.readFileSync(path.join(web, "trophies/window.js"), "utf8");
const env = { TROPHIES: { star: { weekly: true, about: "Weekly." } } };
vm.createContext(env);
vm.runInContext(declarations(["known", "winsOf", "winWords", "agentIdOf", "holderOf", "aboutWords"], source), env);
const trophies = { now: [{ kind: "star" }], wins: { star: { count: 1 } } };
const agent = { id: "moss", label: "Moss", trophies };
const room = { id: "porch", label: "Porch", members: [{ id: "moss" }], trophies };
for (const entries of [[agent, room], [room, agent]]) {
  const words = entries.map(entry => env.aboutWords(entries, entry, "star").replace(entry.label, ""));
  assert.equal(words[0], words[1]);
}
