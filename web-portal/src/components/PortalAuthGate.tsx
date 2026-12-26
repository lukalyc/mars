import { useState, type FormEvent } from "react";
import { AlertCircle, Eye, EyeOff, Lock, RefreshCw } from "lucide-react";
import { PressableButton } from "../motion/spring";

export function AuthCheckingView() {
  return (
    <div className="flex min-h-dvh items-center justify-center bg-hig-canvas p-6 text-hig-ink-secondary">
      <div
        role="status"
        className="flex items-center gap-3 rounded-hig-card border border-hig-sep-subtle bg-hig-surface px-5 py-4 shadow-hig-card"
      >
        <RefreshCw className="h-4 w-4 animate-spin text-hig-active-text" />
        <span className="text-[14px] font-semibold text-hig-ink-primary">
          Checking portal session…
        </span>
      </div>
    </div>
  );
}

export interface PortalLoginFormProps {
  accessCode: string;
  onAccessCodeChange: (value: string) => void;
  authError: string | null;
  submitting: boolean;
  onSubmit: (e: FormEvent<HTMLFormElement>) => void;
}

export function PortalLoginForm({
  accessCode,
  onAccessCodeChange,
  authError,
  submitting,
  onSubmit,
}: PortalLoginFormProps) {
  const [showCode, setShowCode] = useState(false);

  return (
    <div className="flex min-h-dvh items-center justify-center bg-hig-canvas p-6">
      <form
        onSubmit={onSubmit}
        className="w-full max-w-sm rounded-hig-card border border-hig-sep-subtle bg-hig-surface p-6 shadow-hig-overlay"
      >
        <div className="mb-5 flex items-center gap-3.5">
          <div className="flex h-12 w-12 items-center justify-center rounded-hig-control bg-hig-brand text-hig-ink-inverse shadow-hig-control">
            <Lock className="h-5 w-5" />
          </div>
          <div>
            <div className="font-mono text-[12px] font-bold uppercase tracking-[0.08em] text-hig-ink-tertiary">
              Team 118 Robonauts
            </div>
            <h1 className="text-[20px] font-bold tracking-[-0.02em] text-hig-ink-primary">
              MARS Match Portal
            </h1>
          </div>
        </div>
        <label
          htmlFor="portal-access-code"
          className="block text-[13px] font-semibold text-hig-ink-secondary"
        >
          Team access code
        </label>
        <div className="relative mt-2">
          <input
            id="portal-access-code"
            type={showCode ? "text" : "password"}
            value={accessCode}
            onChange={(e) => onAccessCodeChange(e.target.value)}
            placeholder="Enter code"
            autoComplete="current-password"
            autoFocus
            className="h-12 w-full rounded-hig-control border border-hig-sep-subtle bg-hig-inset pr-12 pl-4 text-[16px] text-hig-ink-primary outline-none focus:border-hig-active"
          />
          <button
            type="button"
            onClick={() => setShowCode((v) => !v)}
            aria-pressed={showCode}
            aria-label={showCode ? "Hide access code" : "Show access code"}
            title={showCode ? "Hide access code" : "Show access code"}
            className="hig-pressable absolute top-1 right-1 flex h-10 w-10 items-center justify-center rounded-hig-sm text-hig-ink-tertiary hover:text-hig-ink-primary"
          >
            {showCode ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
          </button>
        </div>
        {authError && (
          <p role="alert" className="mt-2 text-[13px] font-semibold text-hig-err-text">
            {authError}
          </p>
        )}
        <PressableButton
          type="submit"
          disabled={submitting}
          className="mt-5 flex h-12 w-full items-center justify-center rounded-hig-control bg-hig-brand text-[16px] font-bold text-hig-ink-inverse shadow-hig-control disabled:opacity-60"
        >
          {submitting ? "Verifying…" : "Unlock portal"}
        </PressableButton>
      </form>
    </div>
  );
}

export interface AuthErrorViewProps {
  message?: string | null;
  onRetry: () => void;
}

export function AuthErrorView({ message, onRetry }: AuthErrorViewProps) {
  return (
    <div className="flex min-h-dvh items-center justify-center bg-hig-canvas p-6">
      <div
        role="alert"
        className="w-full max-w-sm rounded-hig-card border border-hig-err-border bg-hig-surface p-6 text-center shadow-hig-overlay"
      >
        <AlertCircle className="mx-auto mb-3 h-7 w-7 text-hig-err-text" />
        <h1 className="text-[18px] font-bold text-hig-ink-primary">Connection error</h1>
        <p className="mt-2 text-[14px] text-hig-ink-secondary">
          {message || "Unable to verify portal access."}
        </p>
        <PressableButton
          onClick={onRetry}
          className="mt-5 inline-flex h-11 items-center justify-center gap-2 rounded-hig-control bg-hig-brand px-5 text-[14px] font-bold text-hig-ink-inverse shadow-hig-control"
        >
          <RefreshCw className="h-4 w-4" />
          <span>Retry</span>
        </PressableButton>
      </div>
    </div>
  );
}
