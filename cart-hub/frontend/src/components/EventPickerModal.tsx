import { useState } from "react";
import { Calendar, Check, Wrench, X } from "lucide-react";
import type { TbaEventSummary } from "../types";
import { PressableButton } from "./PressableButton";

interface Props {
  activeEventCode: string;
  events: TbaEventSummary[];
  localEventCodes: string[];
  onClose: () => void;
  onSelectEvent: (eventCode: string, seasonYear?: number) => Promise<void>;
}

export function EventPickerModal({
  activeEventCode,
  events,
  localEventCodes,
  onClose,
  onSelectEvent,
}: Props) {
  const [saving, setSaving] = useState(false);
  const [showCustom, setShowCustom] = useState(false);
  const [customCode, setCustomCode] = useState("");

  const handlePick = async (code: string, year?: number) => {
    const clean = code.trim().toUpperCase();
    if (!clean) return;
    setSaving(true);
    try {
      await onSelectEvent(clean, year);
      onClose();
    } finally {
      setSaving(false);
    }
  };

  const tbaCodes = new Set(events.map((e) => e.event_code.toUpperCase()));
  const extraLocal = localEventCodes.filter(
    (c) => c && c !== "UNMATCHED" && c !== "TEST" && !tbaCodes.has(c.toUpperCase())
  );

  return (
    <div
      className="hig-modal-backdrop fixed inset-0 z-50 flex items-center justify-center p-6"
      onPointerDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="hig-modal-sheet flex max-h-[85vh] w-full max-w-lg flex-col rounded-hig-card border border-hig-sep-subtle hig-glass p-6 text-left">
        <div className="mb-4 flex items-center justify-between gap-3">
          <div>
            <h2 className="text-[22px] font-bold tracking-[-0.02em] text-hig-ink-primary">
              Select active event
            </h2>
            <p className="text-[13px] text-hig-ink-secondary">
              Tap an event below — no keyboard needed.
            </p>
          </div>
          <PressableButton
            onClick={onClose}
            aria-label="Close event picker"
            className="flex h-12 w-12 items-center justify-center rounded-hig-control bg-hig-surface-raised text-hig-ink-primary hig-hover-surface"
          >
            <X className="h-5 w-5" />
          </PressableButton>
        </div>

        <div className="flex-1 space-y-2.5 overflow-y-auto rounded-hig-tile border border-hig-sep-hairline bg-hig-inset p-3">
          {events.map((ev) => {
            const isActive = ev.event_code.toUpperCase() === activeEventCode.toUpperCase();
            return (
              <PressableButton
                key={ev.event_key}
                disabled={saving}
                onClick={() => handlePick(ev.event_code, ev.year)}
                className={`flex w-full items-center justify-between gap-3 rounded-hig-control border px-4 py-3.5 text-left ${
                  isActive
                    ? "border-hig-brand bg-hig-brand text-hig-ink-inverse"
                    : "border-hig-sep-hairline bg-hig-surface-raised text-hig-ink-primary hig-hover-surface"
                }`}
              >
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <span className="font-mono text-[16px] font-bold hig-tabular">
                      {ev.event_code}
                    </span>
                    <span className="truncate text-[15px] font-semibold">
                      {ev.short_name || ev.name}
                    </span>
                  </div>
                  <div
                    className={`mt-0.5 flex items-center gap-1.5 text-[12px] ${
                      isActive ? "text-hig-ink-inverse/80" : "text-hig-ink-tertiary"
                    }`}
                  >
                    <Calendar className="h-3.5 w-3.5 shrink-0" />
                    <span>
                      {ev.start_date} – {ev.end_date}
                    </span>
                  </div>
                </div>
                {isActive && <Check className="h-5 w-5 shrink-0" />}
              </PressableButton>
            );
          })}

          {extraLocal.map((code) => {
            const isActive = code.toUpperCase() === activeEventCode.toUpperCase();
            return (
              <PressableButton
                key={code}
                disabled={saving}
                onClick={() => handlePick(code)}
                className={`flex w-full items-center justify-between gap-3 rounded-hig-control border px-4 py-3.5 text-left ${
                  isActive
                    ? "border-hig-brand bg-hig-brand text-hig-ink-inverse"
                    : "border-hig-sep-hairline bg-hig-surface-raised text-hig-ink-primary hig-hover-surface"
                }`}
              >
                <span className="font-mono text-[16px] font-bold hig-tabular">{code}</span>
                {isActive && <Check className="h-5 w-5 shrink-0" />}
              </PressableButton>
            );
          })}

          <PressableButton
            disabled={saving}
            onClick={() => handlePick("TEST")}
            className={`flex w-full items-center justify-between gap-3 rounded-hig-control border px-4 py-3.5 text-left ${
              activeEventCode.toUpperCase() === "TEST"
                ? "border-hig-brand bg-hig-brand text-hig-ink-inverse"
                : "border-hig-sep-hairline bg-hig-surface-raised text-hig-ink-primary hig-hover-surface"
            }`}
          >
            <div className="flex items-center gap-2.5">
              <Wrench className="h-4 w-4 shrink-0" />
              <div>
                <div className="text-[15px] font-semibold">Practice / Shop (TEST)</div>
                <div
                  className={`text-[12px] ${
                    activeEventCode.toUpperCase() === "TEST"
                      ? "text-hig-ink-inverse/80"
                      : "text-hig-ink-tertiary"
                  }`}
                >
                  Off-event robot testing &amp; shop runs
                </div>
              </div>
            </div>
            {activeEventCode.toUpperCase() === "TEST" && <Check className="h-5 w-5 shrink-0" />}
          </PressableButton>
        </div>

        <div className="mt-4">
          {!showCustom ? (
            <PressableButton
              onClick={() => setShowCustom(true)}
              className="flex h-11 w-full items-center justify-center rounded-hig-control border border-hig-sep-hairline bg-hig-inset text-[13px] font-semibold text-hig-ink-secondary hig-hover-surface"
            >
              Enter custom event code…
            </PressableButton>
          ) : (
            <div className="flex items-center gap-2">
              <input
                value={customCode}
                onChange={(e) => setCustomCode(e.target.value.toUpperCase())}
                placeholder="e.g. TXHOU"
                maxLength={16}
                className="h-12 flex-1 rounded-hig-control border border-hig-sep-subtle bg-hig-inset px-4 font-mono text-[16px] font-bold text-hig-ink-primary outline-none focus:border-hig-active"
              />
              <PressableButton
                disabled={!customCode.trim() || saving}
                onClick={() => handlePick(customCode)}
                className="hig-btn-primary h-12 rounded-hig-control px-5 text-[15px]"
              >
                Use
              </PressableButton>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
