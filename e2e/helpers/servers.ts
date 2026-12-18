import { spawn, spawnSync, type ChildProcess } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

export const E2E_READY_PREFIX = "E2E_READY:";

function isSafeE2ETempDir(dirPath: string): boolean {
  const resolved = path.resolve(dirPath);
  if (!path.basename(resolved).startsWith("mars_e2e_")) {
    return false;
  }
  const tmpBase = path.resolve(os.tmpdir());
  const rel = path.relative(tmpBase, resolved);
  if (rel && !rel.startsWith("..") && !path.isAbsolute(rel)) {
    return true;
  }
  try {
    const realTmp = fs.realpathSync(tmpBase);
    const realTarget = fs.realpathSync(resolved);
    const realRel = path.relative(realTmp, realTarget);
    return Boolean(realRel && !realRel.startsWith("..") && !path.isAbsolute(realRel));
  } catch {
    return false;
  }
}

export interface StartE2EOptions {
  activeMatch?: string;
}

export interface E2EServerContext {
  pitUrl: string;
  cartUrl: string;
  debriefUrl: string;
  debriefCartUrl: string;
  dummyAscopePath: string;
  tempDir: string;
  stop: () => Promise<void>;
}

interface ReadyPayload {
  pitUrl: string;
  cartUrl: string;
  debriefUrl: string;
  debriefCartUrl: string;
  dummyAscopePath: string;
  tempDir: string;
}

export function resolvePythonExe(): string {
  const envPython = process.env.MARS_PYTHON?.trim();
  if (envPython) {
    return envPython;
  }

  for (const candidate of ["python3", "python"]) {
    const probe = spawnSync(candidate, ["--version"], {
      stdio: "ignore",
      timeout: 5_000,
    });
    if (!probe.error && probe.status === 0) {
      return candidate;
    }
  }

  throw new Error(
    "Could not locate a Python 3 interpreter (checked MARS_PYTHON, python3, python). " +
      "Install Python 3 or set MARS_PYTHON to your Python executable path."
  );
}

export async function startE2EServers(
  options: StartE2EOptions = {}
): Promise<E2EServerContext> {
  const scriptPath = path.resolve(__dirname, "seed_e2e_servers.py");
  const pythonExe = resolvePythonExe();
  const args = [scriptPath];
  if (options.activeMatch?.trim()) {
    args.push("--active-match", options.activeMatch.trim());
  }

  const child: ChildProcess = spawn(pythonExe, args, {
    stdio: ["ignore", "pipe", "pipe"],
    env: { ...process.env, PYTHONUNBUFFERED: "1" },
  });

  let stderrBuf = "";
  const stdoutDiagLines: string[] = [];
  const pushDiagLine = (line: string) => {
    if (!line) return;
    stdoutDiagLines.push(line);
    if (stdoutDiagLines.length > 50) {
      stdoutDiagLines.shift();
    }
  };

  child.stderr?.on("data", (chunk: Buffer | string) => {
    stderrBuf += chunk.toString();
  });

  const info = await new Promise<ReadyPayload>((resolve, reject) => {
    let settled = false;
    let stdoutPending = "";

    const cleanupStartupListeners = () => {
      clearTimeout(timer);
      child.stdout?.off("data", onStdoutData);
      child.off("error", onError);
      child.off("close", onEarlyExit);
    };

    const finishResolve = (payload: ReadyPayload) => {
      if (settled) return;
      settled = true;
      cleanupStartupListeners();
      // Keep draining stdout after startup so the child never blocks on a full pipe buffer.
      child.stdout?.resume();
      resolve(payload);
    };

    const finishReject = (err: Error) => {
      if (settled) return;
      settled = true;
      cleanupStartupListeners();
      if (child.exitCode === null && child.signalCode === null) {
        try {
          child.kill("SIGTERM");
        } catch {
          // Ignore kill errors if process already terminated.
        }
      }
      reject(err);
    };

    const formatDiagnostics = () =>
      `stdout:\n${stdoutDiagLines.join("\n")}\nstderr:\n${stderrBuf}`;

    const timer = setTimeout(() => {
      finishReject(
        new Error(`Timed out waiting for E2E servers.\n${formatDiagnostics()}`)
      );
    }, 30_000);

    const processLine = (rawLine: string) => {
      const line = rawLine.trim();
      if (!line) return;
      if (line.startsWith(E2E_READY_PREFIX)) {
        const jsonPart = line.slice(E2E_READY_PREFIX.length).trim();
        try {
          const parsed = JSON.parse(jsonPart) as Partial<ReadyPayload>;
          if (
            typeof parsed.pitUrl !== "string" ||
            typeof parsed.cartUrl !== "string" ||
            typeof parsed.debriefUrl !== "string" ||
            typeof parsed.debriefCartUrl !== "string" ||
            typeof parsed.dummyAscopePath !== "string" ||
            typeof parsed.tempDir !== "string"
          ) {
            throw new Error("Missing required E2E_READY fields");
          }
          finishResolve(parsed as ReadyPayload);
        } catch (err) {
          finishReject(
            new Error(
              `Invalid JSON after ${E2E_READY_PREFIX} from seed_e2e_servers.py: ${jsonPart}\n${String(
                err
              )}\n${formatDiagnostics()}`
            )
          );
        }
      } else {
        pushDiagLine(line);
      }
    };

    const onStdoutData = (chunk: Buffer | string) => {
      stdoutPending += chunk.toString();
      const lines = stdoutPending.split(/\r?\n/);
      stdoutPending = lines.pop() ?? "";
      for (const line of lines) {
        processLine(line);
        if (settled) return;
      }
    };

    const onError = (err: Error) => {
      finishReject(
        new Error(
          `Failed to spawn E2E server helper (${pythonExe}): ${err.message}\n${formatDiagnostics()}`
        )
      );
    };

    const onEarlyExit = (code: number | null, signal: NodeJS.Signals | null) => {
      if (stdoutPending.trim()) {
        pushDiagLine(stdoutPending.trim());
        stdoutPending = "";
      }
      finishReject(
        new Error(
          `seed_e2e_servers.py exited early (code=${code}, signal=${signal}).\n${formatDiagnostics()}`
        )
      );
    };

    child.stdout?.on("data", onStdoutData);
    child.on("error", onError);
    child.on("close", onEarlyExit);
  });

  let stopPromise: Promise<void> | null = null;
  const stop = (): Promise<void> => {
    if (stopPromise) return stopPromise;
    stopPromise = (async () => {
      if (child.exitCode === null && child.signalCode === null) {
        await new Promise<void>((resolve) => {
          let killTimer: ReturnType<typeof setTimeout> | undefined;
          const onExit = () => {
            clearTimeout(termTimer);
            if (killTimer) clearTimeout(killTimer);
            resolve();
          };
          child.once("exit", onExit);

          const termTimer = setTimeout(() => {
            if (child.exitCode === null && child.signalCode === null) {
              try {
                child.kill("SIGKILL");
              } catch {
                // Ignore if child already exited.
              }
              killTimer = setTimeout(() => {
                child.off("exit", onExit);
                resolve();
              }, 1_000);
            } else {
              child.off("exit", onExit);
              resolve();
            }
          }, 5_000);

          try {
            child.kill("SIGTERM");
          } catch {
            clearTimeout(termTimer);
            child.off("exit", onExit);
            resolve();
          }
        });
      }

      if (isSafeE2ETempDir(info.tempDir)) {
        try {
          fs.rmSync(info.tempDir, { recursive: true, force: true });
        } catch {
          // Best-effort belt-and-suspenders temp directory cleanup.
        }
      }
    })();
    return stopPromise;
  };

  return { ...info, stop };
}
