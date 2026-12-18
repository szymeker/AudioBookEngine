import { copyFile, mkdir } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";

const root = new URL("./", import.meta.url);
const output = new URL("../src/audiobook_engine/studio/web/", root);

await build({
  absWorkingDir: fileURLToPath(root),
  entryPoints: { studio: "src/main.tsx" },
  outdir: fileURLToPath(new URL("assets/", output)),
  bundle: true,
  minify: true,
  format: "esm",
  jsx: "automatic",
  target: "es2022",
  legalComments: "linked",
});

await mkdir(output, { recursive: true });
await copyFile(new URL("index.html", root), new URL("index.html", output));
