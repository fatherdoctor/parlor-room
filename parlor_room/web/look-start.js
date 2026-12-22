// The look at the first paint. The head of index.html runs this file as a plain script, after the style file of the default
// look: the browser waits for both before it paints. It sets the attributes that the style files read, data-scheme and
// data-look, on the root element. The modules start later and take over: settings/ui-settings.js has the scheme, and
// looks.js the look. A plain script cannot import, so the names here repeat theirs; tests/test_looks.js compares them.
{
  const DEFAULT_LOOK = "clubhouse";
  // Every look with the schemes that its style file draws, as its look.js says.
  const LOOKS = { clubhouse: ["dark", "light"] };

  const root = document.documentElement;
  const saved = key => {
    try {
      return localStorage.getItem(key);
    } catch {
      // Blocked storage reads as no saved choice.
      return null;
    }
  };

  const theme = saved("parlor-room-theme");
  const deviceScheme = matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  root.dataset.scheme = theme === "light" || theme === "dark" ? theme : deviceScheme;
  const draws = name => LOOKS[name].includes(root.dataset.scheme);

  // The browser has loaded the default style file, or given up on it, before it runs this script. A file that did not
  // load has no rules, and then the page keeps its own style.
  const showDefault = () => {
    const loaded = document.getElementById("default-look")?.sheet?.cssRules.length > 0;
    if (loaded && draws(DEFAULT_LOOK)) root.dataset.look = DEFAULT_LOOK;
    else delete root.dataset.look;
  };

  // The colors that the person chose (settings/colors.js). The server has the choice; this is the copy of this browser.
  try {
    const copy = JSON.parse(saved("parlor-room-colors"));
    if (/^[a-z]+$/.test(copy?.choice)) root.dataset.colors = copy.choice;
    const shades = copy?.[root.dataset.scheme] ?? {};
    for (const [name, color] of Object.entries(shades)) {
      if (/^[a-z-]+$/.test(name) && /^#[0-9a-f]{6}$/.test(color)) root.style.setProperty(`--${name}`, color);
    }
  } catch {
    // A damaged copy gives the standard until the server answers.
  }

  const choice = saved("parlor-room-look");
  const name = Object.hasOwn(LOOKS, choice) ? choice : DEFAULT_LOOK;
  if (name === DEFAULT_LOOK) {
    showDefault();
  } else if (draws(name)) {
    const link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = `/look-${name}/look.css`;
    // A style file that a script adds holds the first paint only when it says so. In a browser without this attribute
    // the page has its own style until the file is there.
    link.setAttribute("blocking", "render");
    // Tells looks.js that this link still gets its load or error event.
    link.dataset.loading = "";
    link.onload = () => { delete link.dataset.loading; };
    link.onerror = () => {
      link.remove();
      if (root.dataset.look === name) showDefault();
    };
    document.head.append(link);
    root.dataset.look = name;
  }
}
