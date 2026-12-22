// Share the native-size service icons and font-independent digits between the key designs.
import claude from "../assets/claude.png";
import codex from "../assets/codex.png";
import antigravity from "../assets/antigravity.png";

const icons = { claude, codex, antigravity };

export const digitPaths = [
  "M4 1C2 1 1 2.5 1 5v4c0 2.5 1 4 3 4s3-1.5 3-4V5c0-2.5-1-4-3-4Z",
  "M2 3.5 4 1v12",
  "M1 4C1 0 7 0 7 4c0 2-2 3.5-3.5 5L1 12v1h6",
  "M1 2C3 0 7 0.5 7 4c0 2-1.5 3-3 3 1.5 0 3 1 3 3 0 3.5-4 4-6 2",
  "M6 13V1L0.8 9H7.5",
  "M7 1H1v6c1-1.5 6-2 6 2.5 0 3.5-3.5 4.5-6 2.5",
  "M7 2C4 0 1 2 1 6v3.5C1 12 2.5 13 4 13s3-1 3-3.5C7 6 3 5.5 1 7.5",
  "M1 1h6L2.5 13",
  "M4 1C0 1 0 7 4 7s4-6 0-6Zm0 6c-4.5 0-4.5 6 0 6s4.5-6 0-6Z",
  "M1 12c3 2 6 0 6-4V4.5C7 2 5.5 1 4 1S1 2 1 4.5C1 8 5 8.5 7 6.5",
];

export function serviceIcon(provider, x, y, size, opacity = 1) {
  return `<image xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="${icons[provider]}"
    x="${x}" y="${y}" width="${size}" height="${size}" opacity="${opacity}"/>`;
}

export function svgImage(svg) {
  return `data:image/svg+xml;base64,${Buffer.from(svg).toString("base64")}`;
}
