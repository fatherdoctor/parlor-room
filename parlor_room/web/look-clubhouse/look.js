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
  // The face of the person who runs the room. No agent gets it.
  person: "curls",
};
