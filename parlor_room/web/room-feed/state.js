import { createSlice, getState } from "../core/store.js";

// The slice of the room's view in the store. Each part has one value for each room ID.
//   feeds      the messages the page holds (joinSnapshot in feed.js)
//   seen       { generation, seq }: the newest message this device showed; also in local storage
//   summaries  the last answer of /api/room/summary (row.js)
//   posts      the messages on their way to the room (outbox.js)
//   adding     true while the dialog that adds an agent is open (index.js)
//   listing    true while the list of the members is open (index.js)
//   details    true while the dialog with the kind of the room is open (index.js)
const slice = createSlice("ui.room-feed", { feeds: {}, seen: {}, summaries: {}, posts: {}, adding: {}, listing: {}, details: {} });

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
