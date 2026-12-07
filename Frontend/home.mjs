// Home (#239): Crestlo's first page. Everything on it is static text in index.html except the latest-forecast
// card, which shows the forecast the map loads, from its "forecast:render" (index.html loads this module before
// map.mjs, so it hears the first one). insights.mjs's homeCard says what the card holds; this module only draws it,
// with textContent.

import {homeCard} from "./insights.mjs";

const body = document.getElementById("home-latest");

function element(tag, text = "", className = "") {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function mapLink(className) {
  const link = element("a", "Open the map", className);
  link.href = "#map";
  return link;
}

function render(detail) {
  const card = homeCard(detail);
  if (card.state === "loading") return;
  if (card.state === "failed") {
    body.replaceChildren(element("p", card.title, "home-latest-title"), element("p", card.text, "home-latest-text"),
      mapLink("btn"));
    return;
  }
  const count = element("p", "", "home-latest-count");
  count.append(element("strong", card.count), ` ${card.unit}`);
  const parts = [element("p", card.title, "home-latest-date"), count, element("p", card.line, "home-latest-line")];
  if (card.note) parts.push(element("p", card.note, "home-latest-note"));
  parts.push(mapLink("btn btn-primary"));
  body.replaceChildren(...parts);
}

document.addEventListener("forecast:render", (event) => render(event.detail));
