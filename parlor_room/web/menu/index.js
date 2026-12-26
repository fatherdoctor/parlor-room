// The three-dot menu of the header and the Connection details dialog.
import { answered, request } from "../core/api.js";
import { connectSettings } from "./live-settings.js";
import { initMenu } from "./ui-menu.js";

export async function sendSetting(body) {
  try {
    const answer = await answered(request("/api/session-setting", body), 15000);
    if (answer?.ok !== true) return "unknown";
    if (answer.result === "gone") return "refused";
    return ["sent", "busy", "refused"].includes(answer.result) ? answer.result : "unknown";
  } catch (error) {
    // A lost answer can mean the change arrived.
    return [400, 401, 403, 404, 409, 410].includes(error?.status) ? "refused" : "unknown";
  }
}

export function init() {
  connectSettings(sendSetting);
  initMenu();
}
