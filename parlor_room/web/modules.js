// The fixed list of page modules (docs/architecture.md, section 5.2). Each folder has one entry file, index.js, whose
// `init` wires the module to the page or fills its slots. They run in this order: the menu listens for Escape
// before the shell does, so one key press closes only the menu and leaves the rail open.
import * as settings from "./settings/index.js";
import * as menu from "./menu/index.js";
import * as messages from "./messages/index.js";
import * as approvals from "./approvals/index.js";
import * as shell from "./shell/index.js";
import * as composer from "./composer/index.js";
import * as sessions from "./sessions/index.js";
import * as roomFeed from "./room-feed/index.js";
import * as rooms from "./rooms/index.js";
import * as access from "./access/index.js";
import * as hosts from "./hosts/index.js";
import * as mail from "./mail/index.js";
import * as usage from "./usage/index.js";
import * as onboard from "./onboard/index.js";
import * as search from "./search/index.js";
import * as trophies from "./trophies/index.js";
import * as exchange from "./exchange/index.js";

export const modules = Object.freeze([
  settings, menu, messages, approvals, shell, composer, sessions, roomFeed, rooms, access, hosts, mail, usage, onboard,
  search, trophies, exchange,
]);
