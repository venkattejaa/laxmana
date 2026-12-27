"use strict";
// Runs before the page is drawn, so that it never appears in other colours first.
const THEMES = {
  night: "Night watch", day: "Daybreak", forest: "Forest", rekha: "Rekha", ocean: "Ocean", holi: "Holi", leaf: "Palm leaf", contrast: "High contrast",
};
const wantsDark = matchMedia("(prefers-color-scheme: dark)"), wantsContrast = matchMedia("(prefers-contrast: more)");
const chosenTheme = () => { const t = localStorage.getItem("theme"); return Object.hasOwn(THEMES, t) ? t : ""; }; // empty: like the system
const applyTheme = () => {
  document.documentElement.dataset.theme = chosenTheme() || (wantsContrast.matches ? "contrast" : wantsDark.matches ? "night" : "day");
};
applyTheme();
wantsDark.onchange = wantsContrast.onchange = applyTheme;
