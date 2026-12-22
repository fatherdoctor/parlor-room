// The table of `clean_body` in room/cli.py: a space-like character becomes a space, and the other characters that the
// room refuses go. People paste both kinds without seeing them.
export function cleanText(text) {
  return text.replace(/[\p{Zs}\p{Zl}\p{Zp}]/gu, " ").replace(/[^\P{C}\n\t]/gu, "");
}
