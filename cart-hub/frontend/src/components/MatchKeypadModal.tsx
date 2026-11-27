import { useState } from "react";
import { Delete, X } from "lucide-react";

interface Props {
  title: string;
  initialEventCode: string;
  initialMatchLabel: string;
  onClose: () => void;
  onSubmit: (matchLabel: string, eventCode: string) => Promise<void>;
}

export function MatchKeypadModal({
  title,
  initialEventCode,
  initialMatchLabel,
  onClose,
  onSubmit,
}: Props) {
  const initialType = /^(P|Q|E)/i.exec(initialMatchLabel)?.[1]?.toUpperCase() as
    | "P"
    | "Q"
    | "E"
    | undefined;
  const initialDigits = /\d+/.exec(initialMatchLabel)?.[0] ?? "";

  const [matchType, setMatchType] = useState<"P" | "Q" | "E">(initialType ?? "Q");
  const [digits, setDigits] = useState<string>(initialDigits);
  const [eventCode, setEventCode] = useState<string>(initialEventCode);
  const [saving, setSaving] = useState(false);

  const appendDigit = (d: string) => {
    setDigits((prev) => (prev.length >= 3 ? prev : prev === "0" ? d : prev + d));
  };

  const handleSave = async () => {
    if (!digits || Number(digits) <= 0) return;
    setSaving(true);
    try {
      await onSubmit(
        `${matchType}${Number(digits)}`,
        eventCode.trim().toUpperCase() || initialEventCode
      );
      onClose();
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-scrim p-4">
      <div className="w-full max-w-lg rounded-lg border border-border-strong bg-surface p-4 text-left">
        <div className="mb-4 flex items-center justify-between gap-3">
          <h2 className="text-xl font-bold text-ink-primary">{title}</h2>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close match keypad"
            className="flex h-12 w-12 items-center justify-center rounded-md border border-border-strong bg-surface-alt text-ink-primary active:bg-surface-hover"
          >
            <X className="h-6 w-6" />
          </button>
        </div>

        <div className="mb-4 grid grid-cols-3 gap-3">
          <div className="col-span-2 rounded-md border border-border-subtle bg-inset px-4 py-3 text-left">
            <div className="text-xs font-semibold uppercase tracking-wider text-ink-muted">
              Match
            </div>
            <div className="text-4xl font-black tracking-tight text-active-text">
              {matchType}
              {digits || "_"}
            </div>
          </div>
          <div className="rounded-md border border-border-subtle bg-inset px-3 py-2 text-left">
            <label className="block text-xs font-semibold uppercase text-ink-muted">
              Event
            </label>
            <input
              value={eventCode}
              onChange={(e) => setEventCode(e.target.value.toUpperCase())}
              className="mt-1 w-full bg-transparent text-lg font-bold text-ink-primary outline-none"
              maxLength={10}
            />
          </div>
        </div>

        <div className="mb-4 grid grid-cols-3 gap-2">
          {(
            [
              ["P", "Practice"],
              ["Q", "Quals"],
              ["E", "Elims"],
            ] as const
          ).map(([code, label]) => (
            <button
              key={code}
              type="button"
              onClick={() => setMatchType(code)}
              className={`h-14 rounded-md text-base font-bold transition ${
                matchType === code
                  ? "bg-active text-ink-inverse"
                  : "border border-border-strong bg-surface-alt text-ink-primary active:bg-surface-hover"
              }`}
            >
              {code} {label}
            </button>
          ))}
        </div>

        <div className="grid grid-cols-3 gap-2">
          {["1", "2", "3", "4", "5", "6", "7", "8", "9", "CLR", "0", "DEL"].map((key) => (
            <button
              key={key}
              type="button"
              onClick={() => {
                if (key === "CLR") setDigits("");
                else if (key === "DEL") setDigits((d) => d.slice(0, -1));
                else appendDigit(key);
              }}
              className="flex h-14 items-center justify-center rounded-md border border-border-strong bg-surface-alt text-2xl font-bold text-ink-primary active:bg-surface-hover"
            >
              {key === "DEL" ? <Delete className="h-7 w-7" /> : key}
            </button>
          ))}
        </div>

        <button
          type="button"
          disabled={!digits || Number(digits) <= 0 || saving}
          onClick={handleSave}
          className="mt-4 h-14 w-full rounded-md bg-ok text-lg font-black text-ink-inverse disabled:opacity-40 active:bg-ok-hover"
        >
          {saving ? "Saving..." : `Save match ${matchType}${digits || ""}`}
        </button>
      </div>
    </div>
  );
}
