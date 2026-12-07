// The page's views (#172, #239): Home, Map, Brief, History, Model health and Research as WAI-ARIA tabs in the
// app bar. A tab shows only once its page is built (index.html marks the others hidden), and the tab row only when
// there are two. The hash names the view, so a link opens it and a new date keeps it (map.mjs keeps the hash); the
// bare address opens Home, and a dated link with no hash the map (viewOf in insights.mjs). The map view stays laid
// out under the others, so Leaflet keeps its size; on a phone it does not, so map.mjs hears "view:change".

import {VIEWS, hashOf, viewAfterKey, viewOf} from "./insights.mjs";

const byId = (id) => document.getElementById(id);
const SHOWN = VIEWS.filter((view) => !byId(`tab-${view}`).hidden);
byId("tabs").hidden = SHOWN.length < 2;

function show(name) {
  document.body.dataset.tab = name;
  for (const view of VIEWS) {
    const selected = view === name;
    const tab = byId(`tab-${view}`);
    tab.setAttribute("aria-selected", String(selected));
    tab.tabIndex = selected ? 0 : -1;
    if (view !== "map") byId(`view-${view}`).hidden = !selected;
  }
  document.dispatchEvent(new CustomEvent("view:change", {detail: name}));
}

// A tab changes the hash in place, not the history: Back leaves the page or goes to the previous date.
function choose(name, focus = false) {
  const {pathname, search} = window.location;
  window.history.replaceState(null, "", `${pathname}${search}${hashOf(name, search)}`);
  show(name);
  if (focus) byId(`tab-${name}`).focus();
}

for (const view of SHOWN) byId(`tab-${view}`).addEventListener("click", () => choose(view));
byId("tabs").addEventListener("keydown", (event) => {
  const next = viewAfterKey(document.body.dataset.tab, event.key, SHOWN);
  if (!next) return;
  event.preventDefault();
  choose(next, true);
});
// Opens the view the link names, and writes that view's own hash: a hash naming a view that is not built yet, or
// none at all, opens Home, or the map for a dated link.
function follow() {
  const {hash, search} = window.location;
  const name = viewOf(hash, SHOWN, search);
  if (hashOf(name, search) === hash) show(name);
  else choose(name);
}

window.addEventListener("hashchange", follow);
window.addEventListener("popstate", follow);
follow();
