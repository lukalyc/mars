import { spawn, type ChildProcess } from "node:child_process";
import fs from "node:fs";
import path from "node:path";

export interface E2EServerContext {
  pitUrl: string;
  cartUrl: string;
  dummyAscopePath: string;
  tempDir: string;
  stop: () => Promise<void>;
}

function resolvePythonExe(): string {
  if (process.env.MARS_PYTHON) return process.env.MARS_PYTHON;
  const condaPython = "C:\\Users\\lryam\\.conda\\envs\\mars\\python.exe";
  if (fs.existsSync(condaPython)) return condaPython;
  return "python";
}

export async function startE2EServers(): Promise<E2EServerContext> {
  const scriptPath = path.resolve(__dirname, "seed_e2e_servers.py");
  const pythonExe = resolvePythonExe();

  const child: ChildProcess = spawn(pythonExe, [scriptPath], {
    stdio: ["ignore", "pipe", "pipe"],
    env: { ...process.env, PYTHONUNBUFFERED: "1" },
  });

  let stderrBuf = "";
  child.stderr?.on("data", (chunk) => {
    stderrBuf += chunk.toString();
  });

  const info = await new Promise<{
    pitUrl: string;
    cartUrl: string;
    dummyAscopePath: string;
    tempDir: string;
  }>((resolve, reject) => {
    let stdoutBuf = "";
    const timer = setTimeout(() => {
      child.kill();
      reject(new Error(`Timed out waiting for E2E servers.\nstderr:\n${stderrBuf}`));
    }, 30_000);

    child.stdout?.on("data", (chunk) => {
      stdoutBuf += chunk.toString();
      const newlineIdx = stdoutBuf.indexOf("\n");
      if (newlineIdx !== -1) {
        const line = stdoutBuf.slice(0, newlineIdx).trim();
        clearTimeout(timer);
        try {
          resolve(JSON.parse(line));
        } catch (err) {
          reject(new Error(`Invalid JSON from seed_e2e_servers.py: ${line}\n${String(err)}`));
        }
      }
    });

    child.on("exit", (code) => {
      clearTimeout(timer);
      reject(
        new Error(
          `seed_e2e_servers.py exited early with code ${code}.\nstdout:\n${stdoutBuf}\nstderr:\n${stderrBuf}`
        )
      );
    });
  });

  const stop = async () => {
    if (!child.killed) {
      child.kill();
    }
    await new Promise<void>((resolve) => {
      const t = setTimeout(resolve, 2_000);
      child.once("exit", () => {
        clearTimeout(t);
        resolve();
      });
    });
    fs.rmSync(info.tempDir, { recursive: true, force: true });
  };

  return { ...info, stop };
}
