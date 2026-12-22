// Draw the two remaining-usage windows at fixed positions on a small key.
import { digitPaths, serviceIcon, svgImage } from "./key_art.mjs";

const labelPaths = {
  h: "M1 1v12m0-5c0-3 6-3 6 0v5",
  d: "M7 1v12m0-5C7 5 1 4 1 9s6 5 6 2",
  "%": "M0.8 13 7.2 1M2 1c-2 0-2 4 0 4s2-4 0-4Zm4 8c-2 0-2 4 0 4s2-4 0-4Z",
  "—": "M1 7h6",
};

function glyphRow(value, x, y, scale, color) {
  const paths = [...value].map((glyph, index) =>
    `<path transform="translate(${index * 9} 0)" d="${digitPaths[glyph] ?? labelPaths[glyph]}"/>`).join("");
  return `<g aria-label="${value}" transform="translate(${x} ${y}) scale(${scale})"
    fill="none" stroke="${color}" stroke-width="1.45" stroke-linecap="round" stroke-linejoin="round">${paths}</g>`;
}

function quotaRow(window, remaining, y, highlight) {
  const value = remaining === null ? "—" : `${remaining}%`;
  const color = remaining === null ? "#858d9b" : remaining <= 20 ? "#fa80b5" : "#ffffff";
  const scale = 2.1;
  const background = highlight
    ? `<rect data-usage-highlight="${window}" x="7" y="${y}" width="130" height="33" rx="7" fill="#29364a" fill-opacity="${highlight}"/>`
    : "";
  return background + glyphRow(window, 15, y + 5, 1.4, "#b5bfce")
    + glyphRow(value, 132 - value.length * 9 * scale, y, scale, color);
}

export function usageKeyImage(provider, fiveHour, weekly, [fiveHourHighlight, weeklyHighlight] = [0, 0]) {
  return svgImage(`<svg xmlns="http://www.w3.org/2000/svg" width="144" height="144" viewBox="0 0 144 144">
    <rect width="144" height="144" rx="14" fill="#000000"/>
    ${serviceIcon(provider, 51, 7, 42)}
    ${quotaRow("5h", fiveHour, 56, fiveHourHighlight)}
    <path d="M14 91h116" stroke="#272b33"/>
    ${quotaRow("7d", weekly, 100, weeklyHighlight)}
  </svg>`);
}
