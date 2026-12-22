// What this look offers. docs/looks.md explains each field.
export default {
  name: "clubhouse",
  label: "Clubhouse",
  schemes: ["dark", "light"],
  // The faces an agent can get. The style file also draws `blank`, for a member with no face word.
  faces: [
    "robot", "glasses", "ears", "cap", "bun", "beard", "hood", "mohawk", "headset", "braids", "owl", "visor",
    "wizard", "frog", "dog",
  ],
  // More faces to choose from. No agent gets one of them by itself, so a longer list changes nobody's face.
  more: [
    "fox", "cat", "bear", "rabbit", "penguin", "panda", "ghost", "alien", "bob", "afro", "pirate", "mustache", "knight",
    "scarf",
  ],
  // The face of the person who runs the room, until the person chooses another one. No agent gets it.
  person: "curls",
};
