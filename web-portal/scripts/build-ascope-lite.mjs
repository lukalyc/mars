import { execSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { patchLiteMainTs } from "./patch-ascope-lite.mjs";

const SCRIPT_DIR = path.dirname(fileURLToPath(import.meta.url));
const PORTAL_ROOT = path.resolve(SCRIPT_DIR, "..");
const VENDOR_DIR = path.join(PORTAL_ROOT, "vendor", "AdvantageScope");
const OUTPUT_DIR = path.join(PORTAL_ROOT, "public", "ascope");
const ASCOPE_REPO = "https://github.com/Mechanical-Advantage/AdvantageScope.git";
// Pin a reviewed upstream release instead of building whatever is on the default branch.
const ASCOPE_REF = process.env.ASCOPE_REF || "v26.0.2";
if (!/^[A-Za-z0-9][A-Za-z0-9._\/-]*$/.test(ASCOPE_REF)) {
  throw new Error(`Invalid ASCOPE_REF: ${ASCOPE_REF}`);
}

function run(cmd, cwd) {
  console.log(`\n> ${cmd}`);
  execSync(cmd, {
    cwd,
    stdio: "inherit",
    env: {
      ...process.env,
      ASCOPE_DISTRIBUTION: "LITE",
    },
  });
}

function main() {
  fs.mkdirSync(path.dirname(VENDOR_DIR), { recursive: true });

  if (!fs.existsSync(path.join(VENDOR_DIR, ".git"))) {
    run(`git clone --depth 1 --branch ${ASCOPE_REF} ${ASCOPE_REPO} "${VENDOR_DIR}"`, PORTAL_ROOT);
  } else {
    run("git checkout -- .", VENDOR_DIR);
    run(`git fetch --depth 1 origin tag ${ASCOPE_REF}`, VENDOR_DIR);
    run(`git checkout --detach ${ASCOPE_REF}`, VENDOR_DIR);
  }

  const liteMainPath = path.join(VENDOR_DIR, "src", "main", "lite", "main.ts");
  if (!fs.existsSync(liteMainPath)) {
    throw new Error(`AdvantageScope Lite entrypoint not found: ${liteMainPath}`);
  }

  const original = fs.readFileSync(liteMainPath, "utf-8");
  const patched = patchLiteMainTs(original);
  fs.writeFileSync(liteMainPath, patched, "utf-8");
  console.log("Patched src/main/lite/main.ts successfully.");

  run("npm install", VENDOR_DIR);
  run("npm run compile", VENDOR_DIR);
  run("npm run wasm:compile", VENDOR_DIR);

  const liteStaticDir = path.join(VENDOR_DIR, "lite", "static");
  if (!fs.existsSync(liteStaticDir)) {
    throw new Error(`Expected AdvantageScope Lite output directory missing: ${liteStaticDir}`);
  }

  fs.rmSync(OUTPUT_DIR, { recursive: true, force: true });
  fs.mkdirSync(OUTPUT_DIR, { recursive: true });
  fs.cpSync(liteStaticDir, OUTPUT_DIR, { recursive: true });

  // Copy shared www/ HTML/CSS assets if not already present inside lite/static/www
  const vendorWww = path.join(VENDOR_DIR, "www");
  const outWww = path.join(OUTPUT_DIR, "www");
  if (fs.existsSync(vendorWww) && !fs.existsSync(outWww)) {
    fs.cpSync(vendorWww, outWww, { recursive: true });
  }

  console.log(`\nAdvantageScope Lite static bundle ready at: ${OUTPUT_DIR}`);
}

main();
