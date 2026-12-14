import { useState } from "react";
import { Delete, Sparkles, Wrench, X } from "lucide-react";
import type { TbaScheduledMatch } from "../types";
import { PressableButton } from "./PressableButton";

interface Props {
  title: string;
  initialEventCode: string;
  initialMatchLabel: string;
  scheduleMatches?: TbaScheduledMatch[];
  suggestedMatchLabel?: string | null;
  showTestRunOption?: boolean;
  isManualOverride?: boolean;
  onClearOverride?: () => Promise<void>;
  onSelectTestRun?: () => Promise<void>;
  onClose: () => void;
  onSubmit: (matchLabel: string, eventCode: string) => Promise<void>;
}

export function MatchKeypadModal({
  title,
  initialEventCode,
  initialMatchLabel,
  scheduleMatches = [],
  suggestedMatchLabel = null,
  showTestRunOption = false,
  isManualOverride = false,
  onClearOverride,
  onSelectTestRun,
  onClose,
  onSubmit,
}: Props) {
  const initialType = /^(P|Q|E)/i.exec(initialMatchLabel)?.[1]?.toUpperCase() as
    | "P"
    | "Q"
    | "E"
    | undefined;
  const initialDigits = /\d+/.exec(initialMatchLabel)?.[0] ?? "";

  const [mode, setMode] = useState<"schedule" | "keypad">(
    scheduleMatches.length > 0 ? "schedule" : "keypad"
  );
  const [matchType, setMatchType] = useState<"P" | "Q" | "E">(initialType ?? "Q");
  const [digits, setDigits] = useState<string>(initialDigits);
  const [eventCode, setEventCode] = useState<string>(initialEventCode);
  const [saving, setSaving] = useState(false);

  const appendDigit = (d: string) => {
    setDigits((prev) => (prev.length >= 3 ? prev : prev === "0" ? d : prev + d));
  };

  const handleSave = async (label?: string) => {
    const targetLabel = label ?? `${matchType}${Number(digits)}`;
    if (!targetLabel || (!label && (!digits || Number(digits) <= 0))) return;
    setSaving(true);
    try {
      await onSubmit(
        targetLabel,
        eventCode.trim().toUpperCase() || initialEventCode
      );
      onClose();
    } finally {
      setSaving(false);
    }
  };

  const handleTestRun = async () => {
    if (!onSelectTestRun) return;
    setSaving(true);
    try {
      await onSelectTestRun();
      onClose();
    } finally {
      setSaving(false);
    }
  };

  const handleClear = async () => {
    if (!onClearOverride) return;
    setSaving(true);
    try {
      await onClearOverride();
      onClose();
    } finally {
      setSaving(false);
    }
  };

  // Put suggested match first, then unplayed/most recent matches cleanly
  const orderedMatches = [...scheduleMatches].sort((a, b) => {
    if (suggestedMatchLabel) {
      if (a.match_label === suggestedMatchLabel) return -1;
      if (b.match_label === suggestedMatchLabel) return 1;
    }
    return 0;
  });

  return (
    <div
      className="hig-modal-backdrop fixed inset-0 z-50 flex items-center justify-center p-6"
      onPointerDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="hig-modal-sheet flex max-h-[88vh] w-full max-w-lg flex-col rounded-hig-card border border-hig-sep-subtle hig-glass p-6 text-left">
        <div className="mb-4 flex items-center justify-between gap-3">
          <div>
            <h2 className="text-[22px] font-bold tracking-[-0.02em] text-hig-ink-primary">
              {title}
            </h2>
            <div className="font-mono text-[13px] text-hig-ink-tertiary">
              Event: {eventCode || initialEventCode}
            </div>
          </div>
          <PressableButton
            onClick={onClose}
            aria-label="Close match picker"
            data-tip="Close without saving."
            className="flex h-12 w-12 items-center justify-center rounded-hig-control bg-hig-surface-raised text-hig-ink-primary hig-hover-surface hig-tip"
          >
            <X className="h-5 w-5" />
          </PressableButton>
        </div>

        {scheduleMatches.length > 0 && (
          <div className="mb-4 grid grid-cols-2 gap-2 rounded-hig-well border border-hig-sep-hairline bg-hig-inset p-1.5">
            <PressableButton
              onClick={() => setMode("schedule")}
              className={`h-11 rounded-hig-control text-[14px] font-bold ${
                mode === "schedule"
                  ? "bg-hig-brand text-hig-ink-inverse"
                  : "text-hig-ink-secondary hig-hover-row"
              }`}
            >
              Team Matches ({scheduleMatches.length})
            </PressableButton>
            <PressableButton
              onClick={() => setMode("keypad")}
              className={`h-11 rounded-hig-control text-[14px] font-bold ${
                mode === "keypad"
                  ? "bg-hig-brand text-hig-ink-inverse"
                  : "text-hig-ink-secondary hig-hover-row"
              }`}
            >
              Manual Keypad
            </PressableButton>
          </div>
        )}

        {mode === "schedule" && scheduleMatches.length > 0 ? (
          <div className="flex-1 space-y-2 overflow-y-auto rounded-hig-tile border border-hig-sep-hairline bg-hig-inset p-3">
            <div className="grid grid-cols-3 gap-2.5">
              {orderedMatches.map((m) => {
                const isSuggested = suggestedMatchLabel === m.match_label;
                const isCurrent = initialMatchLabel === m.match_label;
                return (
                  <PressableButton
                    key={m.match_key}
                    disabled={saving}
                    onClick={() => handleSave(m.match_label)}
                    className={`flex min-h-[60px] flex-col items-start justify-center rounded-hig-control border px-3.5 py-2 text-left ${
                      isSuggested
                        ? "border-hig-brand bg-hig-brand text-hig-ink-inverse"
                        : isCurrent
                          ? "border-hig-active bg-hig-surface-raised text-hig-ink-primary"
                          : "border-hig-sep-hairline bg-hig-surface-raised text-hig-ink-primary hig-hover-surface"
                    }`}
                  >
                    <div className="flex w-full items-center justify-between gap-1">
                      <span className="font-mono text-[18px] font-bold leading-none hig-tabular">
                        {m.match_label}
                      </span>
                      {isSuggested && <Sparkles className="h-3.5 w-3.5 shrink-0" />}
                    </div>
                    <span
                      className={`mt-1 text-[11px] font-semibold ${
                        isSuggested ? "text-hig-ink-inverse/80" : "text-hig-ink-tertiary"
                      }`}
                    >
                      {m.played ? "Played" : "Upcoming"}
                    </span>
                  </PressableButton>
                );
              })}
            </div>
          </div>
        ) : (
          <>
            <div className="mb-4 grid grid-cols-3 gap-3">
              <div className="col-span-2 rounded-hig-tile border border-hig-sep-hairline bg-hig-inset px-4 py-3 text-left">
                <div className="text-[12px] font-semibold uppercase tracking-wider text-hig-ink-tertiary">
                  Match
                </div>
                <div className="font-mono text-[40px] font-bold leading-tight tracking-[-0.03em] text-hig-active hig-tabular">
                  {matchType}
                  {digits || "_"}
                </div>
              </div>
              <label className="rounded-hig-tile border border-hig-sep-hairline bg-hig-inset px-3.5 py-3 text-left focus-within:border-hig-active">
                <span className="block text-[12px] font-semibold uppercase tracking-wider text-hig-ink-tertiary">
                  Event
                </span>
                <input
                  value={eventCode}
                  onChange={(e) => setEventCode(e.target.value.toUpperCase())}
                  className="mt-1.5 w-full bg-transparent font-mono text-[18px] font-bold text-hig-ink-primary outline-none"
                  maxLength={10}
                />
              </label>
            </div>

            <div className="mb-4 grid grid-cols-3 gap-2 rounded-hig-well border border-hig-sep-hairline bg-hig-inset p-1.5">
              {(
                [
                  ["P", "Practice"],
                  ["Q", "Quals"],
                  ["E", "Elims"],
                ] as const
              ).map(([code, label]) => (
                <PressableButton
                  key={code}
                  onClick={() => setMatchType(code)}
                  className={`h-12 rounded-hig-control text-[15px] font-bold ${
                    matchType === code
                      ? "bg-hig-brand text-hig-ink-inverse"
                      : "text-hig-ink-secondary hig-hover-row"
                  }`}
                >
                  {code} {label}
                </PressableButton>
              ))}
            </div>

            <div className="grid grid-cols-3 gap-2.5">
              {["1", "2", "3", "4", "5", "6", "7", "8", "9", "CLR", "0", "DEL"].map((key) => (
                <PressableButton
                  key={key}
                  onClick={() => {
                    if (key === "CLR") setDigits("");
                    else if (key === "DEL") setDigits((d) => d.slice(0, -1));
                    else appendDigit(key);
                  }}
                  className="flex h-14 items-center justify-center rounded-hig-control bg-hig-surface-raised font-mono text-[22px] font-bold text-hig-ink-primary hig-hover-surface hig-tabular"
                >
                  {key === "DEL" ? <Delete className="h-6 w-6" /> : key}
                </PressableButton>
              ))}
            </div>

            <PressableButton
              disabled={!digits || Number(digits) <= 0 || saving}
              onClick={() => handleSave()}
              className="hig-btn-primary mt-5 flex h-14 w-full items-center justify-center rounded-hig-control text-[17px]"
            >
              {saving ? "Saving…" : `Save match ${matchType}${digits || ""}`}
            </PressableButton>
          </>
        )}

        {(showTestRunOption || (isManualOverride && onClearOverride)) && (
          <div className="mt-4 flex flex-wrap gap-2.5">
            {showTestRunOption && onSelectTestRun && (
              <PressableButton
                disabled={saving}
                onClick={handleTestRun}
                className="flex h-12 flex-1 items-center justify-center gap-2 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-4 text-[14px] font-semibold text-hig-ink-primary hig-hover-surface"
              >
                <Wrench className="h-4 w-4" />
                <span>Move to Practice / Test Run</span>
              </PressableButton>
            )}
            {isManualOverride && onClearOverride && (
              <PressableButton
                disabled={saving}
                onClick={handleClear}
                className="flex h-12 flex-1 items-center justify-center rounded-hig-control border border-hig-warn-border bg-hig-warn-surface px-4 text-[14px] font-semibold text-hig-warn-text"
              >
                Return to Auto Sorting
              </PressableButton>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
