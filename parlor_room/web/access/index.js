// Who may use this site: the parts People and Devices of Settings, and the card of a new device that wants to connect.
import { provide } from "../core/slots.js";
import { startConnect } from "./connect.js";
import { DevicesSetting } from "./devices.js";
import { PeopleSetting } from "./people.js";

export function init() {
  provide("settings", { id: "people", order: 40, needs: "administer", component: PeopleSetting });
  provide("settings", { id: "devices", order: 50, component: DevicesSetting });
  startConnect();
}
