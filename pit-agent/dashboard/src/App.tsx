import { useEffect, useState } from "react";
import {
  CheckCircle2,
  CloudUpload,
  ExternalLink,
  Film,
  FolderOpen,
  HardDrive,
  Network,
  RefreshCw,
} from "lucide-react";

interface PitLiveStatus {
  team_number: number;
  cart_connected: boolean;
  cart_url: string | null;
  cart_syncing: boolean;
  cart_detail: string;
  shuttle_connected: boolean;
  shuttle_mount: string | null;
  shuttle_syncing: boolean;
  shuttle_safe_to_remove: boolean;
  shuttle_detail: string;
  ffmpeg_available: boolean;
  ffmpeg_active_file: string | null;
  ffmpeg_pending_count: number;
  rclone_available: boolean;
  upload_active_file: string | null;
  upload_pending_count: number;
  upload_failed_count: number;
  upload_last_error: string | null;
  matches_total: number;
  archive_root: string;
}

interface BundleFileEntry {
  relative_path: string;
  category: string;
  original_filename: string;
  size_bytes: number;
}

interface MatchManifest {
  bundle_id: string;
  event_code: string;
  season_year: number;
  display_name: string;
  event_dir: string;
  updated_at: string;
  files: BundleFileEntry[];
  sync_state: {
    cart_nvme: string;
    shuttle_ssd: string;
    pit_pc: string;
    google_drive: string;
  };
}

function formatBytes(bytes: number): string {
  if (!bytes || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let val = bytes;
  let i = 0;
  while (val >= 1024 && i < units.length - 1) {
    val /= 1024;
    i++;
  }
  return `${val >= 100 || i === 0 ? val.toFixed(0) : val.toFixed(1)} ${units[i]}`;
}

export function App() {
  const [status, setStatus] = useState<PitLiveStatus | null>(null);
  const [matches, setMatches] = useState<MatchManifest[]>([]);
  const [eventFilter, setEventFilter] = useState<string>("ALL");
  const [manualCartUrl, setManualCartUrl] = useState<string>("");
  const [toast, setToast] = useState<string | null>(null);

  const showToast = (msg: string) => {
    setToast(msg);
    window.setTimeout(() => setToast(null), 3500);
  };

  const refreshMatches = async () => {
    try {
      const resp = await fetch("/api/matches");
      if (resp.ok) setMatches(await resp.json());
    } catch {
      // ignore
    }
  };

  useEffect(() => {
    let active = true;
    let ws: WebSocket | null = null;
    let reconnectTimer: number | null = null;

    const connectWs = () => {
      const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
      ws = new WebSocket(`${proto}//${window.location.host}/ws/status`);
      ws.onmessage = (ev) => {
        if (!active) return;
        try {
          setStatus(JSON.parse(ev.data));
        } catch {
          // ignore
        }
      };
      ws.onclose = () => {
        if (active) reconnectTimer = window.setTimeout(connectWs, 2500);
      };
    };

    fetch("/api/status")
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (d && active) setStatus(d);
      })
      .catch(() => {});

    connectWs();
    refreshMatches();
    const timer = window.setInterval(refreshMatches, 4000);
    return () => {
      active = false;
      ws?.close();
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
      window.clearInterval(timer);
    };
  }, []);

  const events = Array.from(new Set(matches.map((m) => m.event_dir))).sort();
  const visibleMatches =
    eventFilter === "ALL" ? matches : matches.filter((m) => m.event_dir === eventFilter);

  const triggerCartSync = async () => {
    try {
      const resp = await fetch("/api/sync/cart", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ cart_url: manualCartUrl.trim() || null }),
      });
      if (resp.ok) {
        const res = await resp.json();
        showToast(`Cart sync complete (+${res.pulled} files)`);
        await refreshMatches();
      }
    } catch {
      showToast("Could not reach Cart Hub");
    }
  };

  const triggerShuttleScan = async () => {
    const resp = await fetch("/api/sync/shuttle", { method: "POST" });
    if (resp.ok) {
      const res = await resp.json();
      showToast(`Shuttle scan complete (+${res.pulled} files)`);
      await refreshMatches();
    }
  };

  const retryUploads = async () => {
    const resp = await fetch("/api/upload/retry", { method: "POST" });
    if (resp.ok) {
      const res = await resp.json();
      showToast(`Queued ${res.queued} pending files for Google Shared Drive`);
    }
  };

  const openFolder = async (bundleId: string) => {
    await fetch(`/api/matches/${encodeURIComponent(bundleId)}/open-folder`, { method: "POST" });
  };

  const openAdvantageScope = async (bundleId: string) => {
    const resp = await fetch(`/api/matches/${encodeURIComponent(bundleId)}/open-advantagescope`, {
      method: "POST",
    });
    if (!resp.ok) {
      showToast("AdvantageScope.exe not found — opening folder or configure executable path");
    }
  };

  return (
    <div className="min-h-screen bg-slate-950 p-5 text-slate-100">
      <div className="mx-auto max-w-7xl space-y-5">
        <header className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-slate-800 bg-slate-900 p-5">
          <div>
            <div className="text-xs font-bold uppercase tracking-widest text-amber-400">
              Team {status?.team_number ?? 118} · Windows 11 Pit Station
            </div>
            <h1 className="text-2xl font-black text-white">Pit Telemetry & Shared Drive Sync</h1>
            <div className="mt-1 font-mono text-xs text-slate-400">
              Local Archive: {status?.archive_root || "C:\\FRC_MatchData"}
            </div>
          </div>
          {toast && (
            <div className="rounded-xl border border-sky-500/60 bg-sky-950/70 px-4 py-2 text-sm font-bold text-sky-200">
              {toast}
            </div>
          )}
        </header>

        {/* Status Cards */}
        <section className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-4">
          {/* Cart Ethernet */}
          <div
            className={`rounded-2xl border p-4 ${
              status?.cart_connected
                ? "border-emerald-500/60 bg-emerald-950/25"
                : "border-slate-800 bg-slate-900"
            }`}
          >
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2 text-sm font-bold text-slate-200">
                <Network className="h-5 w-5 text-sky-400" />
                Cart Ethernet
              </div>
              <span
                className={`rounded-full px-2 py-0.5 text-xs font-bold ${
                  status?.cart_connected
                    ? "bg-emerald-500/20 text-emerald-300"
                    : "bg-slate-800 text-slate-400"
                }`}
              >
                {status?.cart_connected ? "ONLINE" : "WAITING"}
              </span>
            </div>
            <div className="mt-2 text-xs text-slate-300">{status?.cart_detail}</div>
            <div className="mt-3 flex gap-2">
              <input
                placeholder="Optional Cart URL"
                value={manualCartUrl}
                onChange={(e) => setManualCartUrl(e.target.value)}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white outline-none"
              />
              <button
                type="button"
                onClick={triggerCartSync}
                className="shrink-0 rounded-lg bg-sky-500 px-3 py-1.5 text-xs font-black text-slate-950 hover:bg-sky-400"
              >
                Sync
              </button>
            </div>
          </div>

          {/* Shuttle SSD */}
          <div
            className={`rounded-2xl border p-4 ${
              status?.shuttle_safe_to_remove
                ? "border-emerald-400 bg-emerald-950/50"
                : status?.shuttle_connected
                  ? "border-sky-500/60 bg-sky-950/30"
                  : "border-slate-800 bg-slate-900"
            }`}
          >
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2 text-sm font-bold text-slate-200">
                <HardDrive className="h-5 w-5 text-amber-400" />
                Shuttle SSD
              </div>
              <button
                type="button"
                onClick={triggerShuttleScan}
                className="rounded-lg bg-slate-800 px-2.5 py-1 text-xs font-bold text-slate-200 hover:bg-slate-700"
              >
                Scan
              </button>
            </div>
            {status?.shuttle_safe_to_remove ? (
              <div className="mt-2 rounded-lg bg-emerald-500 px-3 py-2 text-xs font-black text-slate-950">
                ✓ SAFE TO REMOVE SHUTTLE
              </div>
            ) : (
              <div className="mt-2 text-xs text-slate-300">{status?.shuttle_detail}</div>
            )}
          </div>

          {/* FFmpeg Post-Processing */}
          <div className="rounded-2xl border border-slate-800 bg-slate-900 p-4">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2 text-sm font-bold text-slate-200">
                <Film className="h-5 w-5 text-violet-400" />
                Limelight → MP4
              </div>
              <span
                className={`rounded-full px-2 py-0.5 text-xs font-bold ${
                  status?.ffmpeg_available
                    ? "bg-emerald-500/20 text-emerald-300"
                    : "bg-amber-500/20 text-amber-300"
                }`}
              >
                {status?.ffmpeg_available ? "FFMPEG READY" : "NO FFMPEG"}
              </span>
            </div>
            <div className="mt-2 text-xs text-slate-300">
              {status?.ffmpeg_active_file
                ? `Transcoding: ${status.ffmpeg_active_file}`
                : `${status?.ffmpeg_pending_count ?? 0} queued for H.264 web conversion`}
            </div>
          </div>

          {/* Google Shared Drive Upload */}
          <div
            className={`rounded-2xl border p-4 ${
              status?.upload_failed_count
                ? "border-rose-500/60 bg-rose-950/20"
                : status?.upload_active_file
                  ? "border-sky-500/60 bg-sky-950/25"
                  : status?.rclone_available
                    ? "border-emerald-500/40 bg-slate-900"
                    : "border-slate-800 bg-slate-900"
            }`}
          >
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2 text-sm font-bold text-slate-200">
                <CloudUpload className="h-5 w-5 text-emerald-400" />
                Google Drive Sync
              </div>
              <div className="flex items-center gap-1.5">
                <span
                  className={`rounded-full px-2 py-0.5 text-[11px] font-bold ${
                    !status?.rclone_available
                      ? "bg-amber-500/20 text-amber-300"
                      : status.upload_active_file
                        ? "bg-sky-500/20 text-sky-300"
                        : status.upload_failed_count > 0
                          ? "bg-rose-500/20 text-rose-300"
                          : "bg-emerald-500/20 text-emerald-300"
                  }`}
                >
                  {!status?.rclone_available
                    ? "NO RCLONE"
                    : status.upload_active_file
                      ? "SYNCING"
                      : status.upload_failed_count > 0
                        ? "ATTENTION"
                        : (status.upload_pending_count ?? 0) === 0
                          ? "SYNCED"
                          : "QUEUED"}
                </span>
                <button
                  type="button"
                  onClick={retryUploads}
                  className="flex items-center gap-1 rounded-lg bg-slate-800 px-2.5 py-1 text-xs font-bold text-slate-200 hover:bg-slate-700"
                >
                  <RefreshCw className="h-3 w-3" />
                  Retry
                </button>
              </div>
            </div>
            <div className="mt-2 text-xs text-slate-300">
              {status?.upload_active_file
                ? `Uploading: ${status.upload_active_file}`
                : `Pending: ${status?.upload_pending_count ?? 0} · Failed: ${status?.upload_failed_count ?? 0}`}
            </div>
            {status?.upload_last_error && (
              <div className="mt-1 truncate text-[11px] text-rose-400">
                {status.upload_last_error}
              </div>
            )}
          </div>
        </section>

        {/* Match Archive Table */}
        <section className="rounded-2xl border border-slate-800 bg-slate-900 p-5">
          <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
            <h2 className="text-lg font-black text-white">
              Synced Match Bundles ({visibleMatches.length})
            </h2>
            <div className="flex items-center gap-2">
              <span className="text-xs font-bold uppercase text-slate-400">Event:</span>
              <select
                value={eventFilter}
                onChange={(e) => setEventFilter(e.target.value)}
                className="rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-sm font-bold text-white outline-none"
              >
                <option value="ALL">All Events</option>
                {events.map((ev) => (
                  <option key={ev} value={ev}>
                    {ev}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="border-b border-slate-800 text-xs font-bold uppercase text-slate-400">
                <tr>
                  <th className="py-3 pr-4">Match</th>
                  <th className="py-3 pr-4">Event</th>
                  <th className="py-3 pr-4">Robot & DS Logs</th>
                  <th className="py-3 pr-4">Field Video</th>
                  <th className="py-3 pr-4">Limelight</th>
                  <th className="py-3 pr-4">Google Drive</th>
                  <th className="py-3 text-right">Pit Tools</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800">
                {visibleMatches.map((m) => {
                  const logs = m.files.filter((f) => f.category === "robot_log");
                  const hoots = m.files.filter((f) => f.category === "hoot_log");
                  const dsLogs = m.files.filter((f) => f.category === "ds_log");
                  const fv = m.files.filter((f) => f.category === "field_video");
                  const ll = m.files.filter((f) => f.category === "limelight_video");
                  const canOpenAScope = logs.length > 0 || hoots.length > 0;
                  return (
                    <tr key={m.bundle_id} className="hover:bg-slate-800/40">
                      <td className="py-3 pr-4 font-black text-sky-300">{m.display_name}</td>
                      <td className="py-3 pr-4 text-slate-300">{m.event_dir}</td>
                      <td className="py-3 pr-4">
                        {logs.length > 0 || hoots.length > 0 || dsLogs.length > 0 ? (
                          <div className="flex flex-wrap gap-1.5 text-xs font-semibold">
                            {logs.length > 0 && (
                              <span className="rounded bg-emerald-500/15 px-2 py-0.5 text-emerald-300">
                                {logs.length} wpilog ({formatBytes(logs.reduce((s, f) => s + f.size_bytes, 0))})
                              </span>
                            )}
                            {hoots.length > 0 && (
                              <span className="rounded bg-sky-500/15 px-2 py-0.5 text-sky-300">
                                {hoots.length} hoot ({formatBytes(hoots.reduce((s, f) => s + f.size_bytes, 0))})
                              </span>
                            )}
                            {dsLogs.length > 0 && (
                              <span className="rounded bg-slate-800 px-2 py-0.5 text-slate-300">
                                {dsLogs.length} DS
                              </span>
                            )}
                          </div>
                        ) : (
                          "—"
                        )}
                      </td>
                      <td className="py-3 pr-4">
                        {fv.length > 0 ? (
                          <span className="text-xs font-semibold text-emerald-300">
                            {formatBytes(fv.reduce((s, f) => s + f.size_bytes, 0))}
                          </span>
                        ) : (
                          "—"
                        )}
                      </td>
                      <td className="py-3 pr-4">
                        {ll.length > 0 ? (
                          <span className="text-xs font-semibold text-emerald-300">
                            {ll.length} file{ll.length > 1 ? "s" : ""}
                          </span>
                        ) : (
                          "—"
                        )}
                      </td>
                      <td className="py-3 pr-4">
                        {m.sync_state.google_drive === "complete" ? (
                          <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/20 px-2.5 py-0.5 text-xs font-bold text-emerald-300">
                            <CheckCircle2 className="h-3.5 w-3.5" />
                            Uploaded
                          </span>
                        ) : (
                          <span className="rounded-full bg-amber-500/20 px-2.5 py-0.5 text-xs font-bold text-amber-300">
                            Queued
                          </span>
                        )}
                      </td>
                      <td className="py-3 text-right">
                        <div className="inline-flex gap-2">
                          <button
                            type="button"
                            disabled={!canOpenAScope}
                            onClick={() => openAdvantageScope(m.bundle_id)}
                            className="inline-flex items-center gap-1.5 rounded-lg bg-sky-500 px-3 py-1.5 text-xs font-black text-slate-950 disabled:opacity-40 hover:bg-sky-400"
                          >
                            <ExternalLink className="h-3.5 w-3.5" />
                            AdvantageScope
                          </button>
                          <button
                            type="button"
                            onClick={() => openFolder(m.bundle_id)}
                            className="inline-flex items-center gap-1.5 rounded-lg bg-slate-800 px-3 py-1.5 text-xs font-bold text-slate-200 hover:bg-slate-700"
                          >
                            <FolderOpen className="h-3.5 w-3.5" />
                            Folder
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })}
                {visibleMatches.length === 0 && (
                  <tr>
                    <td colSpan={7} className="py-10 text-center text-slate-400">
                      No matches synced yet. Plug the Cart Hub into Pit Ethernet or insert FRC_SHUTTLE.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </section>
      </div>
    </div>
  );
}
export default App;
