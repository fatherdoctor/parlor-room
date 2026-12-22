// The colors that the person chooses: the ready sets, and the shades that the page works out from one main color. A choice
// is the name of a set or six-digit hex, as settings_api.py stores it. This file draws nothing and asks nobody, so every
// rule here can be tested.
//
// The standard is what the look draws itself. Any other choice gives a new --main and turns the quiet colors of the look
// (its grounds, lines and plain text) to the hue of that color. Each of them keeps its own luminance, and contrast
// depends on nothing else, so all that was readable stays readable: the names of the members and the status dots, which
// keep their colors, too. A set can also bring its own `shades`; then nothing is worked out.

export const STANDARD = "blue";
// One main color for the dark scheme and one for the light scheme. The names are COLOR_SETS of settings_api.py. The values
// of the standard are those of the default look, for its swatch.
export const COLOR_SETS = Object.freeze({
  blue: { label: "Soft blue", dark: "#93c5fd", light: "#4840c0" },
  warm: { label: "Warm", dark: "#f5bc9a", light: "#9a3f12" },
  green: { label: "Green", dark: "#7fdcb5", light: "#0f6148" },
  violet: { label: "Violet", dark: "#d3b8ff", light: "#7a2aa8" },
  gray: { label: "Gray", dark: "#cdd3de", light: "#4a5163" },
  lime: { label: "Lime", dark: "#d3fc76", light: "#456400" },
  // Plain grays, and a deep blue for the person's own messages. `header`, `theirs` and `busy` are tokens that only a set
  // like this one gives; without them the page takes --panel, --raised and --amber.
  charcoal: { label: "Charcoal", dark: "#6ea8ec", light: "#1d5fa8", shades: {
    dark: { header: "#0b0b0b", page: "#191919", text: "#f0f0f0", panel: "#1f1f1f", raised: "#2f2f2f", theirs: "#1f1f1f",
      line: "#3b3b3b", muted: "#a0a0a0", "hover-muted": "#f0f0f0", bubble: "#1f1f1f", mark: "#26384b", "mark-line": "#3b3b3b",
      current: "#2a2a2a", "current-line": "#3b3b3b", "person-line": "#3b3b3b", edge: "#7a7a7a", "on-mark": "#d3e4f7",
      mine: "#1b2d41", "on-mine": "#f0f0f0", send: "#efefef", "send-line": "#efefef", "on-send": "#191919", busy: "#c96f4f",
      amber: "#fcb316", approval: "#2b251a", "approval-line": "#7a5f2a" },
    light: { header: "#e6e6e6", page: "#f5f5f5", text: "#1a1a1a", panel: "#ffffff", raised: "#e9e9e9", theirs: "#ffffff",
      line: "#d4d4d4", muted: "#5c5c5c", "hover-muted": "#1a1a1a", bubble: "#ffffff", mark: "#d5e4f5", "mark-line": "#d4d4d4",
      current: "#e4e4e4", "current-line": "#d4d4d4", "person-line": "#d4d4d4", edge: "#7a7a7a", "on-mark": "#12335a",
      mine: "#d5e4f5", "on-mine": "#12263b", send: "#1f1f1f", "send-line": "#1f1f1f", "on-send": "#ffffff", busy: "#9e421b",
      amber: "#7d4b00", approval: "#fcf2e3", "approval-line": "#a87a35" },
  } },
});

// The tokens that take the hue, and the ones that the main color stands on as text.
export const TINTED = Object.freeze(["page", "text", "panel", "raised", "line", "muted", "hover-muted", "bubble", "mark",
  "mark-line", "current", "current-line", "person-line", "edge", "on-mark", "mine"]);
// Every token that a choice can change.
export const CHOSEN = Object.freeze([...new Set([...TINTED, "main",
  ...Object.values(COLOR_SETS).flatMap(({ shades = {} }) => Object.values(shades).flatMap(Object.keys))])]);
export const GROUNDS = Object.freeze(["page", "panel", "raised", "bubble", "mark", "current"]);
export const MINIMUM = 4.5;
// A main color with this much color (OKLCH chroma) or more gives the grounds all the color they have in the look; a
// grayer one gives them less.
const FULL_CHROMA = 0.1;

const HEX = /^#[0-9a-f]{6}$/;
const hex = channels => `#${channels.map(value => Math.round(value).toString(16).padStart(2, "0")).join("")}`;
const channels = color => [1, 3, 5].map(at => parseInt(color.slice(at, at + 2), 16));
const linear = value => (value / 255 <= 0.04045 ? value / 255 / 12.92 : ((value / 255 + 0.055) / 1.055) ** 2.4);
const encoded = part => 255 * (part <= 0.0031308 ? part * 12.92 : 1.055 * part ** (1 / 2.4) - 0.055);

function luminance(color) {
  const [red, green, blue] = channels(color).map(linear);
  return 0.2126 * red + 0.7152 * green + 0.0722 * blue;
}

export function contrast(first, second) {
  const [low, high] = [luminance(first), luminance(second)].sort((a, b) => a - b);
  return (high + 0.05) / (low + 0.05);
}

// The two color axes of a color in OKLab (notices/settings-colors.txt), where equal steps look equal.
function colorAxes(color) {
  const [red, green, blue] = channels(color).map(linear);
  const long = Math.cbrt(0.4122214708 * red + 0.5363325363 * green + 0.0514459929 * blue);
  const medium = Math.cbrt(0.2119034982 * red + 0.6806995451 * green + 0.1073969566 * blue);
  const short = Math.cbrt(0.0883024619 * red + 0.2817188376 * green + 0.6299787005 * blue);
  return [1.9779984951 * long - 2.428592205 * medium + 0.4505937099 * short,
    0.0259040371 * long + 0.7827717662 * medium - 0.808675766 * short];
}

function fromOklab(lightness, a, b) {
  const long = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3;
  const medium = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3;
  const short = (lightness - 0.0894841775 * a - 1.291485548 * b) ** 3;
  return hex([4.0767416621 * long - 3.3077115913 * medium + 0.2309699292 * short,
    -1.2684380046 * long + 2.6097574011 * medium - 0.3413193965 * short,
    -0.0041960863 * long - 0.7034186147 * medium + 1.707614701 * short]
    .map(part => encoded(Math.min(1, Math.max(0, part)))));
}

// `color` with the hue of `main` and its own luminance.
function tinted(color, main) {
  const size = ([a, b]) => Math.hypot(a, b);
  const axes = colorAxes(main);
  const strength = size(axes) ? size(colorAxes(color)) * Math.min(1, size(axes) / FULL_CHROMA) / size(axes) : 0;
  const [a, b] = axes.map(axis => axis * strength);
  const wanted = luminance(color);
  let [low, high] = [0, 1];
  for (let turn = 0; turn < 20; turn += 1) {
    const middle = (low + high) / 2;
    if (luminance(fromOklab(middle, a, b)) < wanted) low = middle;
    else high = middle;
  }
  // The two neighbors differ by one step of a channel; the nearer one is it.
  const off = value => Math.abs(luminance(fromOklab(value, a, b)) - wanted);
  return fromOklab(off(low) < off(high) ? low : high, a, b);
}

// The color itself when it is readable on all the grounds, else the nearest step toward white (dark) or black (light).
export function readable(color, scheme, grounds) {
  const end = scheme === "dark" ? 255 : 0;
  let mixed = color;
  for (let step = 0; step <= 100; step += 1) {
    mixed = hex(channels(color).map(value => value + (end - value) * step / 100));
    if (grounds.every(ground => contrast(mixed, ground) >= MINIMUM)) break;
  }
  return mixed;
}

// A choice as the page uses it. Anything that is not one gives the standard.
export function knownChoice(value) {
  if (typeof value !== "string") return STANDARD;
  return Object.hasOwn(COLOR_SETS, value) || HEX.test(value) ? value : STANDARD;
}

// What a choice changes in one scheme: { token: color }. `tokens` are those of the look in that scheme. The standard
// changes nothing, and so does any choice for a look without --main.
export function shadesOf(choice, scheme, tokens) {
  const known = knownChoice(choice);
  if (known === STANDARD || !HEX.test(tokens.main ?? "")) return {};
  const wanted = COLOR_SETS[known]?.[scheme] ?? known;
  const own = COLOR_SETS[known]?.shades;
  if (own) return { ...own[scheme], main: wanted };
  const shades = {};
  for (const name of TINTED) if (HEX.test(tokens[name] ?? "")) shades[name] = tinted(tokens[name], wanted);
  const grounds = GROUNDS.map(name => shades[name]).filter(Boolean);
  return { ...shades, main: readable(wanted, scheme, grounds) };
}
