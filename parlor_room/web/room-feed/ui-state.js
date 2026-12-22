// What the page itself knows about each room, beside the snapshot of the server.
import { createSlice, getState } from "../core/store.js";

// This module's own slice. Each part has one value for each room ID.
//   feeds      the messages the page holds (joinSnapshot)
//   seen       { generation, seq }: the newest message this device showed; also in local storage
//   summaries  the last answer of /api/room/summary (row.js)
//   posts      the message on its way to the room (index.js)
const slice = createSlice("ui.room-feed", { feeds: {}, seen: {}, summaries: {}, posts: {} });

export function roomUi(state = getState()) {
  return state["ui.room-feed"];
}

// `undefined` takes the value out.
export function setRoomUi(part, roomId, value) {
  slice.update(ui => {
    if (ui[part][roomId] === value) return ui;
    const { [roomId]: _, ...rest } = ui[part];
    return { ...ui, [part]: value === undefined ? rest : { ...rest, [roomId]: value } };
  });
}
