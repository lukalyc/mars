import { useEffect, useRef, useState } from "react";
import { AlertTriangle, Check, ChevronDown, ChevronRight, RefreshCw, Terminal } from "lucide-react";
import type { PitUpdateSnapshot, UpdateWorkflowState } from "../types";

type StepPhase = "completed" | "active" | "future";

const BUSY_PIT_STATES: UpdateWorkflowState[] = [
  "downloading",
  "transferring",
  "installing",
  "restarting",
];

// Any of these means the Cart leg of the update is running.
const BUSY_CART_STATES: UpdateWorkflowState[] = [
  "requested",
  "transferring",
  "downloading",
  "installing",
  "restarting",
];

// `progress` is how far the overall update has advanced; `stepRank` is this step's own rank.
function phaseFor(progress: number, stepRank: number): StepPhase {
  if (progress > stepRank) return "completed";
  if (progress === stepRank) return "active";
  return "future";
}

// `state` drives the Pit leg of the update; `cart_update_state` drives the Cart leg.
export function PitUpdateSteps({ updates }: { updates: PitUpdateSnapshot | null }) {
  const [showLogs, setShowLogs] = useState(true);
  const logRef = useRef<HTMLPreElement>(null);

  const logLines = updates?.log_tail ?? [];
  useEffect(() => {
    if (showLogs && logRef.current) {
      logRef.current.scrollTop = logRef.current.scrollHeight;
    }
  }, [logLines.length, showLogs]);

  if (!updates) return null;

  const { state, detail, error, cart_update_state: cartState, progress_pct: rawPct } = updates;

  if (state === "error" || cartState === "error") {
    const message = (error || detail || "").trim();
    if (!message && logLines.length === 0) return null;
    return (
      <div className="flex flex-col gap-2">
        {message && (
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-hig-err-text" />
            <span className="text-[13px] text-hig-err-text">{message}</span>
          </div>
        )}
        {logLines.length > 0 && (
          <pre
            ref={logRef}
            className="hig-scroll-clean max-h-36 overflow-y-auto rounded-hig-sm border border-hig-err-border bg-ink p-2.5 font-mono text-[11px] leading-relaxed text-hig-ink-secondary"
          >
            {logLines.join("\n")}
          </pre>
        )}
      </div>
    );
  }

  const cartBusy = BUSY_CART_STATES.includes(cartState);
  const busy = BUSY_PIT_STATES.includes(state) || cartBusy;

  if (!busy) {
    const message = (detail || "").trim();
    if (!message) return null;
    return (
      <p className="text-[13px] text-hig-ink-secondary hig-tabular">{message}</p>
    );
  }

  const cartInstalling = cartState === "installing" || cartState === "restarting";
  const installRank = cartBusy ? 4 : 3;

  const phases: number[] = [];
  if (state === "downloading") phases.push(1);
  if (state === "transferring") phases.push(3);
  if (state === "installing" || state === "restarting") phases.push(installRank);
  if (cartState === "requested" || cartState === "downloading") phases.push(2);
  if (cartState === "transferring") phases.push(3);
  if (cartInstalling) phases.push(installRank);

  const rank = phases.length > 0 ? Math.max(...phases) : 1;
  const activeText = (detail || "").trim();
  const pct =
    rawPct != null
      ? Math.max(2, Math.min(100, Math.round(rawPct)))
      : Math.round((rank / installRank) * 85);

  const steps: { key: string; label: string; rank: number }[] = [
    { key: "download", label: "Download package", rank: 1 },
    { key: "verify", label: "Verify signature", rank: 2 },
    ...(cartBusy ? [{ key: "push", label: "Push to Cart", rank: 3 }] : []),
    {
      key: "install",
      label: cartInstalling ? "Cart install & restart" : "Install & restart",
      rank: installRank,
    },
  ];

  return (
    <div className="flex flex-col gap-2.5">
      {/* Determinate progress bar */}
      <div className="flex flex-col gap-1.5">
        <div className="flex items-center justify-between gap-2 text-[12px]">
          <span className="truncate font-medium text-hig-active-text">
            {activeText || "Working…"}
          </span>
          <span className="shrink-0 font-mono font-bold text-hig-ink-primary hig-tabular">
            {pct}%
          </span>
        </div>
        <div className="h-2 w-full overflow-hidden rounded-full bg-hig-inset">
          <div
            className="h-full rounded-full bg-hig-brand transition-[width] duration-300 ease-out"
            style={{ width: `${pct}%` }}
          />
        </div>
      </div>

      <div className="flex flex-col gap-2">
        {steps.map((step) => {
          const phase = phaseFor(rank, step.rank);
          const active = phase === "active";
          return (
            <div key={step.key} className="flex items-center gap-2.5">
              <span className="flex w-4 shrink-0 items-center justify-center">
                {phase === "completed" ? (
                  <Check className="h-3.5 w-3.5 text-hig-ok" strokeWidth={3.2} />
                ) : active ? (
                  <RefreshCw className="h-3.5 w-3.5 animate-spin text-hig-active" />
                ) : (
                  <span className="h-1 w-1 rounded-full bg-hig-sep-strong" />
                )}
              </span>
              <div className="flex min-w-0 flex-col gap-0.5">
                <span
                  className={`text-[13px] ${
                    active
                      ? "font-semibold text-hig-ink-primary"
                      : "text-hig-ink-tertiary"
                  }`}
                >
                  {step.label}
                </span>
              </div>
            </div>
          );
        })}
      </div>

      {logLines.length > 0 && (
        <div className="flex flex-col gap-1.5 pt-1">
          <button
            type="button"
            onClick={() => setShowLogs((v) => !v)}
            className="flex items-center gap-1.5 self-start text-[12px] font-semibold text-hig-ink-secondary hover:text-hig-ink-primary"
          >
            <Terminal className="h-3.5 w-3.5" />
            <span>Installer output ({logLines.length} lines)</span>
            {showLogs ? (
              <ChevronDown className="h-3.5 w-3.5" />
            ) : (
              <ChevronRight className="h-3.5 w-3.5" />
            )}
          </button>
          {showLogs && (
            <pre
              ref={logRef}
              className="hig-scroll-clean max-h-36 overflow-y-auto rounded-hig-sm border border-hig-sep-hairline bg-ink p-2.5 font-mono text-[11px] leading-relaxed text-hig-ink-secondary"
            >
              {logLines.join("\n")}
            </pre>
          )}
        </div>
      )}
    </div>
  );
}
