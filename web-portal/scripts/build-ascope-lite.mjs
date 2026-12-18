import { execFileSync } from "node:child_process";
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
// Supports tags (e.g. v26.0.2), branch names, and commit SHAs.
const ASCOPE_REF = process.env.ASCOPE_REF || "v26.0.2";
if (!/^[A-Za-z0-9][A-Za-z0-9._\/-]*$/.test(ASCOPE_REF)) {
  throw new Error(`Invalid ASCOPE_REF: ${ASCOPE_REF}`);
}

function runGit(args, cwd) {
  console.log(`\n> git ${args.join(" ")}`);
  execFileSync("git", args, {
    cwd,
    stdio: "inherit",
  });
}

function runNpm(args, cwd) {
  console.log(`\n> npm ${args.join(" ")}`);
  const isWin = process.platform === "win32";
  execFileSync(isWin ? "npm.cmd" : "npm", args, {
    cwd,
    stdio: "inherit",
    shell: isWin,
    env: {
      ...process.env,
      ASCOPE_DISTRIBUTION: "LITE",
    },
  });
}

function hasValidHead(cwd) {
  try {
    execFileSync("git", ["rev-parse", "--verify", "HEAD"], {
      cwd,
      stdio: "ignore",
    });
    return true;
  } catch {
    return false;
  }
}

function resolveCommitRef(cwd, ref) {
  const candidates = [
    `${ref}^{commit}`,
    `refs/remotes/origin/${ref}^{commit}`,
    `refs/tags/${ref}^{commit}`,
  ];
  for (const candidate of candidates) {
    try {
      const sha = execFileSync("git", ["rev-parse", "--verify", "--quiet", candidate], {
        cwd,
        encoding: "utf-8",
        stdio: ["ignore", "pipe", "ignore"],
      }).trim();
      if (sha) return sha;
    } catch {
      // try next candidate
    }
  }
  throw new Error(`Unable to resolve ASCOPE_REF '${ref}' to a git commit after fetching origin`);
}

function checkoutAscopeRef() {
  if (!fs.existsSync(path.join(VENDOR_DIR, ".git"))) {
    fs.mkdirSync(VENDOR_DIR, { recursive: true });
    runGit(["init"], VENDOR_DIR);
    runGit(["remote", "add", "origin", ASCOPE_REPO], VENDOR_DIR);
  } else {
    if (hasValidHead(VENDOR_DIR)) {
      runGit(["checkout", "--", "."], VENDOR_DIR);
    }
    try {
      runGit(["remote", "set-url", "origin", ASCOPE_REPO], VENDOR_DIR);
    } catch {
      runGit(["remote", "add", "origin", ASCOPE_REPO], VENDOR_DIR);
    }
  }

  // Fetch directly into FETCH_HEAD so tags, branches, and full commit SHAs all work uniformly.
  // Fall back to a full (unshallowed if needed) fetch if the remote rejects a shallow fetch for a short/older SHA.
  try {
    runGit(["fetch", "--depth", "1", "origin", ASCOPE_REF], VENDOR_DIR);
    runGit(["checkout", "--force", "--detach", "FETCH_HEAD"], VENDOR_DIR);
  } catch {
    console.log(
      `Shallow fetch for '${ASCOPE_REF}' failed; falling back to full fetch to resolve ref/SHA...`
    );
    const isShallow = fs.existsSync(path.join(VENDOR_DIR, ".git", "shallow"));
    const fetchArgs = isShallow
      ? ["fetch", "--unshallow", "--tags", "origin"]
      : ["fetch", "--tags", "origin"];
    runGit(fetchArgs, VENDOR_DIR);
    const resolvedCommit = resolveCommitRef(VENDOR_DIR, ASCOPE_REF);
    runGit(["checkout", "--force", "--detach", resolvedCommit], VENDOR_DIR);
  }
}

function main() {
  fs.mkdirSync(path.dirname(VENDOR_DIR), { recursive: true });
  checkoutAscopeRef();

  const liteMainPath = path.join(VENDOR_DIR, "src", "main", "lite", "main.ts");
  if (!fs.existsSync(liteMainPath)) {
    throw new Error(`AdvantageScope Lite entrypoint not found: ${liteMainPath}`);
  }

  const original = fs.readFileSync(liteMainPath, "utf-8");
  const patched = patchLiteMainTs(original);
  fs.writeFileSync(liteMainPath, patched, "utf-8");
  console.log("Patched src/main/lite/main.ts successfully.");

  runNpm(["ci"], VENDOR_DIR);
  runNpm(["run", "compile"], VENDOR_DIR);
  runNpm(["run", "wasm:compile"], VENDOR_DIR);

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

  const resolvedCommit = execFileSync("git", ["rev-parse", "HEAD"], {
    cwd: VENDOR_DIR,
    encoding: "utf-8",
  }).trim();

  const portalManifest = {
    ascope: true,
    ref: ASCOPE_REF,
    commit: resolvedCommit,
    builtAt: new Date().toISOString(),
  };
  fs.writeFileSync(
    path.join(OUTPUT_DIR, "portal-manifest.json"),
    `${JSON.stringify(portalManifest, null, 2)}\n`,
    "utf-8"
  );

  console.log(`\nAdvantageScope Lite static bundle ready at: ${OUTPUT_DIR}`);
}

main();
