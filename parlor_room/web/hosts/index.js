// Owner-only remote hosts in Settings. The application starts this module separately.
import { provide } from "../core/slots.js";
import { HostsSetting } from "./host-list.js";

export function init() {
  provide("settings", { id: "hosts", order: 60, needs: "administer", component: HostsSetting });
}
