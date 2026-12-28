# Looks

A look changes how the page is drawn: its colors, corners, type weights and faces. It never changes what the page says or does.

The page starts with the look that `web/looks.js` names as the default. When more than one look is there, **Settings → Look** offers the choice. The choice belongs to one browser, next to the choice of the theme. The theme (System, Light, Dark) stays its own choice, and a look draws both schemes.

The look is there at the first paint. The head of `web/index.html` links the style file of the default look, and the small script after it, `web/look-start.js`, sets `data-scheme` and `data-look` before the browser paints. When this device has another saved choice, that script also adds the style file of that look and asks the browser to hold the first paint for it. A browser that does not know this request (`blocking="render"`) shows the page's own style until the file is there. `web/looks.js` takes over when the page's modules start.

A look that does not load gives way to the default. When the default does not load either, the page keeps the style of its own stylesheets, and everything works.

## Make a look

1. Make the folder `parlor_room/web/look-NAME/`. `NAME` is one word of `a-z`.
2. Write `look.js`:

   ```js
   export default {
     name: "NAME",
     label: "Name in Settings",
     schemes: ["dark", "light"],
     faces: ["one", "two", "three", "four", "five", "six", "seven", "eight"],
     person: "you",
     rooms: ["nine", "ten", "eleven", "twelve"],
   };
   ```

   `schemes` lists what the style file draws. With only one of the two, the page keeps its own style in the other scheme. `faces` are the words an agent can get, at least eight, because a room holds eight agents. `person` is the word for the person who runs the room. `more` can list further faces that a person can choose; no agent gets one of them by itself, so a new one there changes nobody's face. `rooms` are the pictures of the rooms in the list of chats, at least four, in the order in which a room without a choice of its own gets one. They are no faces: no agent gets one, and the choice of a member does not show them. No word stands twice in `faces`, `more` and `rooms`, no room picture is one of the faces or the word of `person`, and neither `blank` nor `group` is a room picture. The style file draws each of them and the word of `person` (step 7).
3. Write `look.css`. Every rule starts with `[data-look="NAME"]`. The rules for light start with `[data-look="NAME"][data-scheme="light"]`, and the ones for one ready color set with `[data-look="NAME"][data-colors="name"]`, because the root element then has `data-colors`. A rule on `body` inside `@media (min-width: 44.0625rem)` gives the wide page colors of its own. The name of each `@keyframes` starts with `NAME-`.
4. Set every color token of `shell/app.css` in each scheme, and the eight member colors `--look-teal`, `--look-blue`, `--look-violet`, `--look-rose`, `--look-amber`, `--look-green`, `--look-slate` and `--look-brown`. The pages outside a room follow these tokens. Give the main color as six-digit hex in `--main` and its text in `--on-main`: **Settings → Colors** replaces `--main` and turns the quiet tokens that `web/lib/colors.js` lists to the hue of the chosen color. `--mine` and `--on-mine` are the ground and the text of the person's own message when a look fills it; let them follow `--main` and `--on-main`, or give both a quiet pair of their own, as the default look does on a wide page. A look without `--main` keeps its own colors.
5. Put images in the same folder as `.png` files. A face image is a square. The look sets the size on the page, about 22 to 64 pixels. Draw pixel art small (the default look uses 20 by 20 pixels and `image-rendering: pixelated`) and any other image at 128 by 128 pixels or more. The page's security header refuses `data:` addresses and other sites, and the server sends no other kind of image and no font file. Use system fonts.
6. Add `NAME` to `LOOKS` in `web/looks.js`, and to `LOOKS` in `web/look-start.js` with the same `schemes` as in `look.js`. No other file of the page names a look, except that the head of `web/index.html` links the default. To change the default, change `DEFAULT_LOOK` in both scripts and that link.
7. Run `node tests/test_looks.js`. It checks the folder against `LOOKS`, the reach of each rule, the files a rule names, the contrast, and that a rule draws every word of `faces`, `more` and `rooms` and the word of `person`. A word of `faces`, `more` or `person` needs only one rule that mentions it, so grouping them in `:is(...)` is enough. Each word of `rooms` needs one selector of its own, `[data-look="NAME"] .face[data-face="word"]`, and grouping the pictures in `:is(...)` does not count. When the look has color tokens of its own, add their pairs to `OWN_PAIRS` in that file.

Work of others needs a permissive license, and its notice goes into `NOTICE` in the same pull request.

## The parts of the page

The markup is the same for every look.

| Part | Elements |
|---|---|
| Frame | `.workspace` with `.rail`, `main.room` and `.room-side` (the members, on a wide page) |
| In `.room`, in this order | `.room-head` (`.room-title` with `h1` and, in a shared room or when the room is paused or outside its hours, `.room-about` (`.room-kind` with `.short` for a wide page and `.brief` for a phone, and `.room-state` for the pause or the hours), then `.face-row`), `.feed`, `.draft-place` (`.unreached` and `.draft-image`), `.composer` (`.picker`, `textarea`, `.at-button`, `.add-button`, `.asks`, `.send-line`, `.send-button`), then `.room-facts`, the row of facts under the box on a wide page only; a person who may not write has `.view-only` there instead. The box is the same as in a one-on-one chat |
| The faces in the head | `.face-row` with one button for each member; on a phone only the first ones, and then `.open-members`, the button for the list |
| The menu of a face | `.member-menu` with `.menu-body`: `.member`, `.menu-items`, `.actions`, `.menu-note` |
| A message | `.message[data-kind]` with `.face` and `.body`; in the body `.by` (`.name`, `.handle` and `.provider` of a member without a chat name, `time`), `.copy`, `.image`, `.fold`. A later message of a group has no `.face` and no `.by`: its body starts with the author for a screen reader only and `time.group-time`. A notice has no `.face` and no `.by`: its `time` follows the text |
| Members and dialogs | `.member` with `.face`, the name and `small`. In the list of the members the name and `.handle` stand in `.member-head`; in the menu of a face and in the mention picker the name stands in `.name` and the `.handle` in `small`, with `.list-name` in the menu and `.provider` in the picker. Also `.room-dialog`, `.dialog-head`, `.facts`, `.pitch`, `.name-form`, `.face-choices`, `.colors`, `.actions`, `.primary`, `.quiet` |
| Lists and text | `.session-button`, `.unread`, `.new-notes`, `.empty-room` (`.faces`, `.choices`), `.new-line`, `.mention` (with `.at-person` when it names the person; the message then has `data-to-person`), `.table-scroll` |

A one-on-one chat draws the same `.message[data-kind]` with `.body` and `.copy`, without a face and without `.by`, so one rule for the bubble serves both. Its time is `.stamp`. On a phone it stands at the end of the last line. On a wide page it shows while the pointer is on the message, and while the message or the conversation has the keyboard focus. Put `.room` before a rule that places the face or its column.

States are attributes:

| Attribute | On | Meaning |
|---|---|---|
| `data-kind` | a message | `message` or `notice` |
| `data-role` | a message or a member | `operator` (a person) or `agent`. The sender of a person's message is a button as well, and its look can fill the message: `--mine` is the ground and `--on-mine` all the text on it |
| `data-colors` | the root element | the name of the ready color set that the person chose, or none for a color of their own. A set can also give `--header`, `--theirs` (the ground of the agents' messages) and `--busy`; read them with `var(--header, var(--panel))`, because most sets have none |
| `data-color` | a message, a member or a face | the member's color, one of the eight names. The row of a group room in the list of chats gives `amber` to the picture instead: the room is no member |
| `data-busy` | a face | the member's session works now. The look draws a small sign; the word "busy" stands beside it for a screen reader |
| `data-away` | a face | no message reaches the member: it is offline, paused, muted or asleep. The word stands beside it for a screen reader |
| `data-follows` | a message in a room | in a group room, the message belongs to the same group as the one above it, by author, time and addressee. In a one-on-one chat, the message above it has the same author |
| `data-other` | a message in a room | it is of a person, but not of the one who reads the page |
| `data-new` | a line at the foot of the feed, a number in the list of chats | new talk. The line is `.new-line`: it tells how much came since the person read the feed, and offers it. The number is `.unread`: the lines that went to the person, at the row of a chat. No message has it |
| `data-folded` | a message | a long text, cut off with a button to open it |
| `data-short` | a message | one plain paragraph of at most 40 characters |

## A wide page

From `44.0625rem` (705 px) on, a page has room for more than one panel, and it is drawn more quietly than a phone. A phone keeps its bubbles, and so does a group room on every width.

- **Lines** stand only between the panels, round the message box, round code and round the bubbles of a group room. Only the message box has a shadow.
- **A message of a one-on-one chat** has no frame and no ground. The person's own message has a quiet ground, stands at the right and is at most 75% wide.
- **A message of a group room** is a bubble as wide as the message box, with the ground `--raised` and the line `--line`. The person's own message has the same width and a light tint of `--accent`, with the name at the left and the face at the right, after the time. In the clubhouse look the own bubble has its sharp corner at the top right and the others at the top left. The message of another person looks like that of an agent.
- **A group in a room** shows the face and name once, at the start, on every width. Every message shows its time at the right end of its bubble: the first one in the line of the name, and a later one as `time.group-time` in the first line of the text, in a column of its own. Every message keeps its author for screen readers. The gap between two groups is four times the gap inside a group, the same steps on a phone and on a wide page. In a one-on-one chat, consecutive messages of one author share a face and name, and the person’s own messages have only the time.
- **The text column** is 46.25rem wide, the same in a chat and in a room. Reading text is 0.875rem on a line of 1.3125rem.
- **The top bar** is 2.5rem high. Its buttons keep their full target.

The shared stylesheets hold these sizes and places, so every look has them. The look brings the colors. A color set of **Settings → Colors** writes its shades on the root element. The default look therefore sets its wide colors on `body`, inside `@media (min-width: 44.0625rem)`: a value there goes before one from the root. So the main color of a set, such as the blue of Charcoal, still marks links, Send and the focus, and the grounds, the lines and the messages are the same with every set, but for the tint of the own message in a group room. `node tests/test_looks.js` checks the contrast of these colors too.

## Faces

`span.face` is an empty box with the member's face word in `data-face`. The look draws it, for example as a background image. `faceWords` in `web/looks.js` gives each member a word: from its ID, the same on every device, and never the same one twice in a room while faces are left. A look also draws `blank`, for a member with no word. The name beside the face always says who it is.

The same box stands in the row of a group room in the list of chats, with one word of `rooms` in `data-face` and `amber` in `data-color`, a ground that reads as no member color. `roomPictures` in `web/looks.js` gives each room one: the choice of the person in **More → Rename** (`.room-pictures`) stays, and the rooms without one take the first free word in the order of `rooms`, so one comes twice only when none is left. The choices go before the rooms without one, so a room that takes or gives up a picture of its own can move the rooms before it. A room that joins at the end with no picture of its own changes nobody. The row of a one-on-one chat keeps the face and the color of its agent. A page with a look that has no pictures shows the `blank` face in every group room row, and **More → Rename** then offers no choice.

"Everyone" in the mention picker is no member. A look can give it a sign of three heads with the word `group`: draw `.face[data-face="group"]` in `look.css`, outside `@media`, in the same style as the other faces. The rule is all it needs: `looks.js` finds it when the style file loads, and `look.js` does not name the word. Keep `group` out of `faces`, so that no agent gets it. A look without the rule shows the `blank` face there. The face has no member color, so the sign must stand out from the ground that the look gives a face without one.

## Colors of members

A member has the color that the room's configuration gives it. `colorWords` in `web/looks.js` gives a color to each other member by the same rule as a face: from its ID, the same on every device, and not one that a member before it has. The strong colors go first, then `brown`, then `slate`. A member that joins at the end changes nobody's color.

## What a look may never change

- **The words.** No text from CSS, and no part hidden that has no other place.
- **The order** on the page and the order of the focus.
- **The targets.** Every control stays at least 44 by 44 pixels on a phone, and the focus outline stays visible.
  The eye sees less: a button has an invisible border of `--tap-edge`, and its ground stops there. So a look sets
  `background-color` on a button and never the `background` shorthand, and it draws no `border` on one.
- **The states.** A busy face has a sign with a form of its own, not only a color. A person and an agent differ by a word too.
- **Readable text.** 4.5:1 for text and 3:1 for the edge of a control, in every scheme. Text sizes follow the reader's text size, so use `rem`.
- **The edge of a phone.** In full screen the round corners of a phone cut into the page, so a room keeps a least space there: `--room-side`, `--room-top`, `--room-bottom` and `--room-gap` of `room-feed/room-feed.css`. A look draws nothing across a corner.
- **Calm.** Nothing moves for a reader who asked for reduced motion.

## Release note

A release that adds a look or changes the default says so in one line: "The whole page has a new look".
