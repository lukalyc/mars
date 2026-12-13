import { AlertTriangle, Check, RefreshCw } from "lucide-react";
import type { PitUpdateSnapshot, UpdateWorkflowState } from "../types";

type StepPhase = "completed" | "active" | "future";

const BUSY_PIT_STATES: UpdateWorkflowState[] = [
  "downloading",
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
  if (!updates) return null;

  const { state, detail, error, cart_update_state: cartState } = updates;

  if (state === "error" || cartState === "error") {
    const message = (error || detail || "").trim();
    if (!message) return null;
    return (
      <div className="flex items-center gap-2">
        <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-hig-err-text" />
        <span className="text-[13px] text-hig-err-text">{message}</span>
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
              {active && activeText && (
                <span className="text-[12px] text-hig-active-text">{activeText}</span>
              )}
            </div>
          </div>
        );
      })}
    </div>
  );
}
