// Compose the Stream Deck key's status frame with a high-resolution service icon.
import { digitPaths, serviceIcon, svgImage } from "./key_art.mjs";
import waiting from "../com.rupicat.ai-cli-monitor.sdPlugin/images/waiting.svg";
import working from "../com.rupicat.ai-cli-monitor.sdPlugin/images/working.svg";
import unreadDone from "../com.rupicat.ai-cli-monitor.sdPlugin/images/unread.svg";
import idle from "../com.rupicat.ai-cli-monitor.sdPlugin/images/key.svg";
import offline from "../com.rupicat.ai-cli-monitor.sdPlugin/images/offline.svg";

const frames = { waiting, working, unreadDone, idle, offline };
const countColors = ["#fa80b5", "#62d7a0", "#70adff"];

function countFooter(counts, countFontSize) {
  if (!counts) return "";
  // Draw the digits as paths so the key is independent of installed fonts.
  const symbols = counts.replaceAll(" ", "");
  let advance = 0;
  let column = 0;
  const glyphs = [...symbols].map((symbol) => {
    const path = symbol === "·"
      ? `<circle cx="${advance + 3.5}" cy="7" r="0.9" fill="white" stroke="none"/>`
      : `<path d="${digitPaths[symbol]}" transform="translate(${advance} 0)" stroke="${countColors[column]}"/>`;
    advance += symbol === "·" ? 8 : 9;
    if (symbol === "·") column += 1;
    return path;
  }).join("");
  const scale = Math.min(countFontSize / 14, 104 / advance);
  const lineWidth = advance * scale;
  const width = Math.ceil(lineWidth) + 16;
  const height = Math.ceil(14 * scale) + 10;
  return `<rect x="${(144 - width) / 2}" y="${132 - height}" width="${width}" height="${height}"
    rx="8" fill="#11151c" fill-opacity="0.72" stroke="white" stroke-opacity="0.28" stroke-width="1.5"/>
    <g aria-label="${counts}" transform="translate(${(144 - lineWidth) / 2} ${127 - 14 * scale}) scale(${scale})"
      fill="none" stroke-width="1.45" stroke-linecap="round" stroke-linejoin="round">${glyphs}</g>`;
}

export function keyBackground(provider, status, opacity, counts, countFontSize, pulse = 1) {
  const icon = serviceIcon(provider, 18, 18, 108, opacity / 100);
  const frame = frames[status].replace('<g opacity="1">', '<g opacity="' + pulse + '">');
  const footer = countFooter(counts, countFontSize);
  const image = frame.replace("</svg>", `${icon}${footer}</svg>`);
  return svgImage(image);
}
