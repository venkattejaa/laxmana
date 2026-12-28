"use strict";
// Runs before the page is drawn, so that it never appears in other colours first.
const THEMES = {
  night: "Night watch", day: "Daybreak", forest: "Forest", rekha: "Rekha", ocean: "Ocean", holi: "Holi", leaf: "Palm leaf", contrast: "High contrast",
};
const wantsDark = matchMedia("(prefers-color-scheme: dark)"), wantsContrast = matchMedia("(prefers-contrast: more)");
const chosenTheme = () => { const t = localStorage.getItem("theme"); return t === "system" || Object.hasOwn(THEMES, t) ? t : ""; }; // empty: nothing chosen yet
const applyTheme = () => {
  const t = chosenTheme(), system = t === "system";
  document.documentElement.dataset.theme = t && !system ? t : wantsContrast.matches ? "contrast" : system && !wantsDark.matches ? "day" : "night";
};
applyTheme();
wantsDark.onchange = wantsContrast.onchange = applyTheme;
