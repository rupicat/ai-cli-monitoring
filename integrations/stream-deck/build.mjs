// Bundle the plugin for Stream Deck's embedded Node.js runtime.
import { build } from "esbuild";
import { readFile, readdir, writeFile } from "node:fs/promises";
import { join } from "node:path";

const output = "com.rupicat.ai-cli-monitor.sdPlugin/bin";
await build({
  entryPoints: ["src/plugin.mjs"],
  outfile: `${output}/plugin.mjs`,
  platform: "node",
  target: "node20",
  format: "esm",
  bundle: true,
  loader: { ".png": "dataurl", ".svg": "text" },
  legalComments: "eof",
  banner: {
    js: 'import { createRequire } from "node:module"; const require = createRequire(import.meta.url);',
  },
});

const lock = JSON.parse(await readFile("package-lock.json", "utf8"));
const dependencies = Object.entries(lock.packages).filter(([path, metadata]) => path && !metadata.dev);
const notices = await Promise.all(dependencies.map(async ([path, metadata]) => {
  const license = (await readdir(path)).find((name) => /^license(?:\.|$)/i.test(name));
  if (!license) throw new Error(`Missing bundled license for ${path}`);
  const name = path.slice(path.lastIndexOf("node_modules/") + "node_modules/".length);
  return `${name} ${metadata.version}\n\n${await readFile(join(path, license), "utf8")}`;
}));
await writeFile(`${output}/THIRD-PARTY-NOTICES.txt`, notices.join("\n\n"));
