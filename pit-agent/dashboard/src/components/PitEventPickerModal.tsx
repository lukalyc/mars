import { useState } from "react";
import { Check, Wrench, X } from "lucide-react";
import { PressableButton } from "../motion/spring";

interface Props {
  activeEventCode: string;
  seasonYear?: number;
  localEventCodes?: string[];
  onClose: () => void;
  onSelectEvent: (eventCode: string, seasonYear?: number) => Promise<boolean | void>;
}

export function PitEventPickerModal({
  activeEventCode,
  seasonYear = new Date().getFullYear(),
  localEventCodes = [],
  onClose,
  onSelectEvent,
}: Props) {
  const [saving, setSaving] = useState(false);
  const [customCode, setCustomCode] = useState("");
  const [error, setError] = useState<string | null>(null);

  const handlePick = async (code: string) => {
    const clean = code.trim().replace(/\s+/g, "_");
    if (!clean) return;
    setSaving(true);
    setError(null);
    try {
      const ok = await onSelectEvent(clean, seasonYear);
      if (ok !== false) {
        onClose();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not set active event.");
    } finally {
      setSaving(false);
    }
  };

  const extraLocal = localEventCodes.filter(
    (c) => c && !["UNMATCHED", "_UNSORTED", "_STAGING", "TEST"].includes(c)
  );
  const previewClean = customCode.trim().replace(/\s+/g, "_");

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
              Set active event
            </h2>
            <p className="text-[13px] text-hig-ink-secondary">
              Synced automatically down to the Cart Hub &amp; Shuttle SSD.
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

        {error && (
          <div
            role="alert"
            className="mb-3 rounded-hig-control border border-hig-err-border bg-hig-err-surface px-3.5 py-2.5 text-[13px] font-semibold text-hig-err-text"
          >
            {error}
          </div>
        )}

        <div className="mb-4 rounded-hig-tile border border-hig-sep-hairline bg-hig-inset p-3.5">
          <label className="block text-[12px] font-semibold uppercase tracking-wider text-hig-ink-tertiary">
            Event name
          </label>
          <div className="mt-2 flex items-center gap-2">
            <input
              autoFocus
              value={customCode}
              onChange={(e) => setCustomCode(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && previewClean && !saving) {
                  void handlePick(previewClean);
                }
              }}
              placeholder="e.g. Manor"
              maxLength={24}
              className="h-11 flex-1 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-4 font-mono text-[15px] font-bold text-hig-ink-primary outline-none focus:border-hig-active"
            />
            <PressableButton
              disabled={!previewClean || saving}
              onClick={() => handlePick(previewClean)}
              className="hig-btn-primary h-11 rounded-hig-control px-5 text-[14px]"
            >
              Set Event
            </PressableButton>
          </div>
          <div className="mt-2 font-mono text-[12px] text-hig-ink-tertiary">
            Folder: {seasonYear}_{previewClean || activeEventCode}/
          </div>
        </div>

        <div className="flex-1 space-y-2 overflow-y-auto rounded-hig-tile border border-hig-sep-hairline bg-hig-inset p-3">
          {extraLocal.map((code) => {
            const isActive = code.toLowerCase() === activeEventCode.toLowerCase();
            return (
              <PressableButton
                key={code}
                disabled={saving}
                onClick={() => handlePick(code)}
                className={`flex w-full items-center justify-between gap-3 rounded-hig-control border px-4 py-3 text-left ${
                  isActive
                    ? "border-hig-brand bg-hig-brand text-hig-ink-inverse"
                    : "border-hig-sep-hairline bg-hig-surface-raised text-hig-ink-primary hig-hover-surface"
                }`}
              >
                <span className="font-mono text-[15px] font-bold hig-tabular">{code}</span>
                {isActive && <Check className="h-5 w-5 shrink-0" />}
              </PressableButton>
            );
          })}

          <PressableButton
            disabled={saving}
            onClick={() => handlePick("TEST")}
            className={`flex w-full items-center justify-between gap-3 rounded-hig-control border px-4 py-3 text-left ${
              activeEventCode.toUpperCase() === "TEST"
                ? "border-hig-brand bg-hig-brand text-hig-ink-inverse"
                : "border-hig-sep-hairline bg-hig-surface-raised text-hig-ink-primary hig-hover-surface"
            }`}
          >
            <div className="flex items-center gap-2.5">
              <Wrench className="h-4 w-4 shrink-0" />
              <span className="text-[14px] font-semibold">Practice (TEST)</span>
            </div>
            {activeEventCode.toUpperCase() === "TEST" && <Check className="h-5 w-5 shrink-0" />}
          </PressableButton>
        </div>
      </div>
    </div>
  );
}
