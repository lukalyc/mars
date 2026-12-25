import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import * as esbuild from "esbuild";

const SCRIPT_DIR = path.dirname(fileURLToPath(import.meta.url));
const PORTAL_ROOT = path.resolve(SCRIPT_DIR, "..");
const TESTS_DIR = path.join(PORTAL_ROOT, "tests");

const API_ENTRY_POINTS = [
  "functions/api/_lib/auth.ts",
  "functions/api/_lib/gdrive.ts",
  "functions/api/auth.ts",
  "functions/api/events.ts",
  "functions/api/matches.ts",
  "functions/api/logs/index.ts",
  "functions/api/logs/[[path]].ts",
  "functions/api/media/[[path]].ts",
];

async function main() {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "team118-web-portal-test-"));
  try {
    // Emit a module package.json in the temp directory so Node 20/22 treats shared ESM chunks as ES modules.
    fs.writeFileSync(path.join(tmpDir, "package.json"), '{"type":"module"}\n', "utf-8");

    await esbuild.build({
      absWorkingDir: PORTAL_ROOT,
      entryPoints: API_ENTRY_POINTS,
      outdir: tmpDir,
      outbase: ".",
      format: "esm",
      platform: "node",
      target: "node20",
      bundle: true,
      splitting: true,
      sourcemap: "inline",
      logLevel: "warning",
    });

    await esbuild.build({
      absWorkingDir: PORTAL_ROOT,
      entryPoints: ["src/motion/spring.tsx"],
      outfile: path.join(tmpDir, "src/motion/spring.js"),
      format: "esm",
      platform: "browser",
      target: "node20",
      jsx: "automatic",
      bundle: true,
      sourcemap: "inline",
      logLevel: "warning",
    });

    await esbuild.build({
      absWorkingDir: PORTAL_ROOT,
      entryPoints: ["src/utils/portalHelpers.ts"],
      outfile: path.join(tmpDir, "src/utils/portalHelpers.js"),
      format: "esm",
      platform: "node",
      target: "node20",
      bundle: true,
      sourcemap: "inline",
      logLevel: "warning",
    });

    const testFiles = fs
      .readdirSync(TESTS_DIR)
      .filter((f) => f.endsWith(".test.mjs"))
      .sort()
      .map((f) => path.join(TESTS_DIR, f));

    if (testFiles.length === 0) {
      throw new Error(`No *.test.mjs files found in ${TESTS_DIR}`);
    }

    const result = spawnSync(process.execPath, ["--test", ...testFiles], {
      cwd: PORTAL_ROOT,
      stdio: "inherit",
      env: {
        ...process.env,
        WEB_PORTAL_API_BUILD_DIR: tmpDir,
      },
    });

    if (result.error) {
      throw result.error;
    }
    if (result.status !== 0) {
      process.exitCode = result.status ?? 1;
    }
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
}

main().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
