import { useEffect, useRef, useState, type FormEvent } from "react";
import {
  AlertTriangle,
  ArrowLeft,
  CheckCircle2,
  Download,
  ExternalLink,
  Eye,
  EyeOff,
  Search,
  Upload,
  X,
} from "lucide-react";
import type { CartLiveStatus, MatchManifest } from "../types";
import {
  PAIRING_BODY_SHA256_HEADER,
  PAIRING_CHALLENGE_HEADER,
  PAIRING_NONCE_HEADER,
  PAIRING_SIGNATURE_HEADER,
  buildSingleFileMultipart,
  computeCartChallengeProof,
  computeRequestSignature,
  isValidPairingHex,
  newPairingChallenge,
  timingSafeEqualHex,
} from "../pairingCrypto";
import { formatBytes, formatMatchDisplayLabel, formatTime, readErrorDetail } from "../utils";

const PAIRING_TOKEN_STORAGE_KEY = "team118_ds_pairing_token";
const MAX_DS_LOG_BYTES = 512 * 1024 * 1024;
const BROWSER_SIGNED_DS_LOG_LIMIT_BYTES = 128 * 1024 * 1024;

function loadStoredPairingToken(): string {
  try {
    return window.sessionStorage.getItem(PAIRING_TOKEN_STORAGE_KEY) ?? "";
  } catch {
    return "";
  }
}

function saveStoredPairingToken(token: string): void {
  try {
    if (token) {
      window.sessionStorage.setItem(PAIRING_TOKEN_STORAGE_KEY, token);
    } else {
      window.sessionStorage.removeItem(PAIRING_TOKEN_STORAGE_KEY);
    }
  } catch {
    // sessionStorage may be unavailable in restricted browser contexts
  }
}

function formatLogLabel(category: string, filename?: string): string {
  switch (category) {
    case "hoot_log":
      return "CTRE .hoot log";
    case "ds_log": {
      const lower = filename?.toLowerCase() ?? "";
      if (lower.endsWith(".wpilogxz")) return "Driver Station log (.wpilogxz)";
      if (lower.endsWith(".wpilog")) return "Driver Station log (.wpilog)";
      if (lower.endsWith(".dsevents")) return "Driver Station events (.dsevents)";
      if (lower.endsWith(".dslog")) return "Driver Station log (.dslog)";
      return "Driver Station log";
    }
    default:
      return "WPILib log";
  }
}

function encodeRelativePath(relativePath: string): string {
  return relativePath
    .split("/")
    .map((seg) => encodeURIComponent(seg))
    .join("/");
}

function isLoopbackHost(hostname: string): boolean {
  const lower = hostname.toLowerCase();
  return lower === "localhost" || lower === "127.0.0.1" || lower === "::1" || lower === "[::1]";
}

interface UploadSummary {
  successMessage: string | null;
  errors: string[];
}

export function DriverStationView() {
  const [bundles, setBundles] = useState<MatchManifest[]>([]);
  const [status, setStatus] = useState<CartLiveStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [offlineError, setOfflineError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [uploadSummary, setUploadSummary] = useState<UploadSummary | null>(null);
  const [searchQuery, setSearchQuery] = useState("");
  const [pairingRequired, setPairingRequired] = useState(false);
  const [pairingToken, setPairingToken] = useState<string>(loadStoredPairingToken);
  const [showPairingToken, setShowPairingToken] = useState(false);
  const [pairingVerified, setPairingVerified] = useState(false);
  const [verifyingPairing, setVerifyingPairing] = useState(false);
  const [pairingError, setPairingError] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const pairingInputRef = useRef<HTMLInputElement>(null);
  const pairingDetailsRef = useRef<HTMLDetailsElement>(null);
  const verifySeqRef = useRef(0);
  const pairingTokenRef = useRef<string>(pairingToken);

  const lastRawRef = useRef<string>("");
  const showKioskLink =
    typeof window !== "undefined" && isLoopbackHost(window.location.hostname);

  const handlePairingTokenChange = (nextValue: string) => {
    verifySeqRef.current += 1;
    setVerifyingPairing(false);
    pairingTokenRef.current = nextValue;
    setPairingToken(nextValue);
    saveStoredPairingToken(nextValue);
    setPairingVerified(false);
    setPairingError(null);
  };

  const verifyPairingToken = async (candidate: string): Promise<boolean> => {
    const trimmed = candidate.trim();
    if (!trimmed) return false;
    try {
      const challenge = newPairingChallenge();
      const resp = await fetch(`/api/health?challenge=${encodeURIComponent(challenge)}`, {
        cache: "no-store",
      });
      if (!resp.ok) return false;
      const data: { pairing_proof?: string | null } = await resp.json();
      const expected = computeCartChallengeProof(trimmed, challenge);
      return timingSafeEqualHex(data.pairing_proof, expected);
    } catch {
      return false;
    }
  };

  const revealPairingError = (message: string) => {
    setPairingVerified(false);
    setPairingError(message);
    if (pairingDetailsRef.current) {
      pairingDetailsRef.current.open = true;
    }
    pairingInputRef.current?.focus();
  };

  const handleVerifyPairing = async (event?: FormEvent) => {
    event?.preventDefault();
    const candidate = pairingToken.trim();
    if (!candidate) {
      revealPairingError("Enter the pairing token from cart-config.yaml or your station setup.");
      return;
    }
    const seq = ++verifySeqRef.current;
    setVerifyingPairing(true);
    setPairingError(null);
    try {
      const ok = await verifyPairingToken(candidate);
      if (verifySeqRef.current !== seq || pairingTokenRef.current.trim() !== candidate) return;
      setPairingVerified(ok);
      if (!ok) {
        revealPairingError("Verification failed — check the pairing token and Cart Hub connection.");
      }
    } finally {
      if (verifySeqRef.current === seq) {
        setVerifyingPairing(false);
      }
    }
  };

  const load = async () => {
    try {
      const [bundlesResp, statusResp, healthResp] = await Promise.all([
        fetch("/api/bundles?role=ds"),
        fetch("/api/status"),
        fetch("/api/health"),
      ]);
      if (!bundlesResp.ok) {
        const detail = await readErrorDetail(bundlesResp);
        setOfflineError(detail ?? `Cart Hub returned HTTP ${bundlesResp.status}.`);
        return;
      }
      const text = await bundlesResp.text();
      if (text !== lastRawRef.current) {
        const parsed = JSON.parse(text);
        lastRawRef.current = text;
        setBundles(parsed);
      }
      if (statusResp.ok) {
        setStatus(await statusResp.json());
      }
      if (healthResp.ok) {
        const health: { pairing_required?: boolean } = await healthResp.json();
        const required = Boolean(health.pairing_required);
        setPairingRequired(required);
        if (!required) {
          setPairingVerified(false);
          setPairingError(null);
        }
      }
      setOfflineError(null);
    } catch {
      setOfflineError("Cart Hub unreachable — check Ethernet connection and retrying automatically.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
    const onVis = () => {
      if (!document.hidden) void load();
    };
    const timer = window.setInterval(() => {
      if (!document.hidden) void load();
    }, 4000);
    document.addEventListener("visibilitychange", onVis);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVis);
    };
  }, []);

  const handleUploadClick = () => {
    if (pairingRequired && !pairingToken.trim()) {
      revealPairingError("Enter the pairing token from cart-config.yaml or your station setup.");
      return;
    }
    fileInputRef.current?.click();
  };

  const handleUploadDsLogs = async (files: FileList | null) => {
    if (!files || files.length === 0) return;
    const token = pairingToken.trim();
    if (pairingRequired && !token) {
      revealPairingError("Enter the pairing token from cart-config.yaml or your station setup.");
      setUploadSummary({
        successMessage: null,
        errors: ["Pairing token required to upload Driver Station logs."],
      });
      if (fileInputRef.current) fileInputRef.current.value = "";
      return;
    }

    setUploading(true);
    setUploadSummary(null);
    let activeCount = 0;
    let autoSetActive = false;
    let stagedCount = 0;
    let unsortedCount = 0;
    let testCount = 0;
    let dupCount = 0;
    const activeTargets = new Set<string>();
    let stagedReason: string | null = null;
    const errors: string[] = [];

    try {
      if (pairingRequired) {
        const verified = await verifyPairingToken(token);
        if (!verified) {
          if (pairingTokenRef.current.trim() === token) {
            revealPairingError("Verification failed — check the pairing token and Cart Hub connection.");
          }
          setUploadSummary({
            successMessage: null,
            errors: ["Cart Hub pairing verification failed — upload aborted."],
          });
          return;
        }
        if (pairingTokenRef.current.trim() === token) {
          setPairingVerified(true);
          setPairingError(null);
        }
      }

      for (const file of Array.from(files)) {
        if (file.size > MAX_DS_LOG_BYTES) {
          errors.push(`${file.name}: exceeds maximum allowed size (512 MB)`);
          continue;
        }
        if (pairingRequired && file.size > BROWSER_SIGNED_DS_LOG_LIMIT_BYTES) {
          errors.push(
            `${file.name}: exceeds 128 MB browser-signed upload limit — use the background DS pusher for large logs up to 512 MB.`
          );
          continue;
        }
        let phase: "local" | "network" = "local";
        try {
          let resp: Response;
          if (pairingRequired) {
            const bytes = new Uint8Array(await file.arrayBuffer());
            const { boundary, body, bodySha256 } = buildSingleFileMultipart(
              "file",
              file.name,
              bytes,
              "application/octet-stream"
            );
            phase = "network";
            const nonceResp = await fetch("/api/pairing/nonce", { cache: "no-store" });
            if (!nonceResp.ok) {
              const detail = await readErrorDetail(nonceResp);
              errors.push(
                `${file.name}: ${detail ?? `failed to get pairing nonce (HTTP ${nonceResp.status})`}`
              );
              continue;
            }
            const nonceData: { nonce?: string } = await nonceResp.json().catch(() => ({}));
            const nonce = typeof nonceData.nonce === "string" ? nonceData.nonce : "";
            if (!isValidPairingHex(nonce)) {
              errors.push(`${file.name}: Cart Hub returned an invalid pairing nonce`);
              continue;
            }
            phase = "local";
            const challenge = newPairingChallenge();
            const signature = computeRequestSignature(
              token,
              nonce,
              "POST",
              "/api/ds/upload",
              "",
              bodySha256,
              challenge
            );
            if (!signature) {
              errors.push(`${file.name}: could not sign upload request`);
              break;
            }
            phase = "network";
            resp = await fetch("/api/ds/upload", {
              method: "POST",
              headers: {
                "Content-Type": `multipart/form-data; boundary=${boundary}`,
                [PAIRING_BODY_SHA256_HEADER]: bodySha256,
                [PAIRING_NONCE_HEADER]: nonce,
                [PAIRING_CHALLENGE_HEADER]: challenge,
                [PAIRING_SIGNATURE_HEADER]: signature,
              },
              body,
            });
            if (resp.status === 403) {
              const detail = await readErrorDetail(resp);
              if (pairingTokenRef.current.trim() === token) {
                revealPairingError("Pairing token was rejected by Cart Hub.");
              }
              errors.push(
                `${file.name}: pairing rejected (${detail ?? "HTTP 403"}) — check the pairing token and try again.`
              );
              break;
            }
          } else {
            const form = new FormData();
            form.append("file", file, file.name);
            phase = "network";
            resp = await fetch("/api/ds/upload", { method: "POST", body: form });
          }
          if (!resp.ok) {
            const detail = await readErrorDetail(resp);
            errors.push(`${file.name}: ${detail ?? `HTTP ${resp.status}`}`);
            continue;
          }
          const data: {
            bundle_id?: string | null;
            display_name?: string;
            deduplicated?: boolean;
            file?: { sort_reason?: string | null };
          } = await resp.json().catch(() => ({}));
          const bundleId = data.bundle_id ?? "";
          if (data.deduplicated) {
            dupCount += 1;
          } else if (bundleId === "_STAGING_INBOX") {
            stagedCount += 1;
            if (!stagedReason && data.file?.sort_reason) {
              stagedReason = data.file.sort_reason;
            }
          } else if (bundleId === "_UNSORTED" || bundleId.startsWith("_UNSORTED_")) {
            unsortedCount += 1;
          } else if (bundleId.includes("_Test_") || bundleId.startsWith("Test_")) {
            testCount += 1;
          } else {
            activeCount += 1;
            const reasonLower = data.file?.sort_reason?.toLowerCase() ?? "";
            if (
              reasonLower.includes("active match set") ||
              reasonLower.includes("auto-set")
            ) {
              autoSetActive = true;
            }
            if (data.display_name) {
              activeTargets.add(data.display_name);
            } else if (bundleId) {
              activeTargets.add(bundleId);
            }
          }
        } catch (err) {
          if (phase === "local") {
            errors.push(
              `${file.name}: ${err instanceof Error ? err.message : "could not read or sign file"}`
            );
          } else {
            errors.push(`${file.name}: could not reach Cart Hub`);
          }
        }
      }

      const parts: string[] = [];
      if (activeCount > 0) {
        const targetText =
          activeTargets.size === 1
            ? formatMatchDisplayLabel(Array.from(activeTargets)[0])
            : status?.session.mode === "active" && status.session.display_name
              ? `active match (${formatMatchDisplayLabel(status.session.display_name)})`
              : "active match";
        const autoSuffix = autoSetActive ? " (Active Match auto-set from FMS log)" : "";
        parts.push(
          `Uploaded ${activeCount} Driver Station file${activeCount === 1 ? "" : "s"} to ${targetText}${autoSuffix}.`
        );
      }
      if (stagedCount > 0) {
        const reasonSuffix = stagedReason ? ` (${stagedReason})` : "";
        parts.push(
          `Uploaded ${stagedCount} Driver Station file${stagedCount === 1 ? "" : "s"} to Staging Inbox${reasonSuffix} — assign on Cart kiosk.`
        );
      }
      if (testCount > 0) {
        parts.push(
          `Saved ${testCount} Driver Station file${testCount === 1 ? "" : "s"} to Test Run.`
        );
      }
      if (unsortedCount > 0) {
        parts.push(
          `Saved ${unsortedCount} idle/non-FMS Driver Station file${unsortedCount === 1 ? "" : "s"} to Unsorted.`
        );
      }
      if (dupCount > 0) {
        parts.push(
          `Skipped ${dupCount} duplicate Driver Station file${dupCount === 1 ? "" : "s"} already on Cart Hub.`
        );
      }

      setUploadSummary({
        successMessage: parts.length > 0 ? parts.join(" ") : null,
        errors,
      });
      await load();
    } finally {
      setUploading(false);
      if (fileInputRef.current) fileInputRef.current.value = "";
    }
  };

  const activeMatchDisplay =
    status?.session.mode === "active" && status.session.display_name
      ? formatMatchDisplayLabel(status.session.display_name)
      : null;
  const activeEventDisplay = status?.event_code || null;

  const trimmedQuery = searchQuery.trim().toLowerCase();
  const filteredBundles = trimmedQuery
    ? bundles.filter((b) => {
        if (b.display_name.toLowerCase().includes(trimmedQuery)) return true;
        if (
          formatMatchDisplayLabel(b.display_name, b.season_year, b.match_type, b.match_number)
            .toLowerCase()
            .includes(trimmedQuery)
        ) {
          return true;
        }
        if (b.event_code.toLowerCase().includes(trimmedQuery)) return true;
        if (b.bundle_id.toLowerCase().includes(trimmedQuery)) return true;
        if (b.custom_label && b.custom_label.toLowerCase().includes(trimmedQuery)) return true;
        return b.files.some((f) => f.original_filename.toLowerCase().includes(trimmedQuery));
      })
    : bundles;

  const autoSyncActive = Boolean(
    status?.ds_connected &&
      (status?.ds_status === "syncing" ||
        status?.ds_status === "ready" ||
        status?.ds_status === "error")
  );

  const pairingForm = (
    <form
      onSubmit={handleVerifyPairing}
      className={autoSyncActive ? "pt-2.5" : "mt-3 border-t border-border-subtle pt-3"}
    >
      <div className="flex flex-wrap items-center gap-2">
        <label
          htmlFor="ds-pairing-token"
          className="text-xs font-semibold text-hig-ink-secondary"
        >
          Pairing Token
        </label>
        <div className="flex h-10 min-w-[200px] max-w-xs flex-1 items-center rounded-hig-sm border border-hig-sep-subtle bg-hig-inset pl-3 pr-1 focus-within:border-hig-sep-strong">
          <input
            ref={pairingInputRef}
            id="ds-pairing-token"
            type={showPairingToken ? "text" : "password"}
            value={pairingToken}
            onChange={(e) => handlePairingTokenChange(e.target.value)}
            placeholder="Enter pairing token"
            autoComplete="off"
            spellCheck={false}
            className="h-full min-w-0 flex-1 bg-transparent font-mono text-xs text-hig-ink-primary placeholder:text-hig-ink-tertiary outline-none"
          />
          <button
            type="button"
            onClick={() => setShowPairingToken((prev) => !prev)}
            aria-label={showPairingToken ? "Hide pairing token" : "Show pairing token"}
            aria-pressed={showPairingToken}
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-hig-sm text-hig-ink-secondary hig-hover-surface hig-pressable"
          >
            {showPairingToken ? (
              <EyeOff className="h-4 w-4" />
            ) : (
              <Eye className="h-4 w-4" />
            )}
          </button>
        </div>
        <button
          type="submit"
          disabled={verifyingPairing || !pairingToken.trim()}
          className="flex h-10 items-center rounded-hig-control hig-btn-tertiary hig-hover-surface hig-pressable px-3 text-xs disabled:opacity-50"
        >
          {verifyingPairing ? "Verifying..." : "Verify"}
        </button>
        <span
          className={`rounded-full border px-3 py-1 font-mono text-xs font-semibold ${
            pairingVerified
              ? "border-hig-ok-border bg-hig-ok-surface text-hig-ok-text"
              : "border-hig-warn-border bg-hig-warn-surface text-hig-warn-text"
          }`}
        >
          {pairingVerified ? "Paired" : "Pairing required to upload"}
        </span>
      </div>
      {pairingError && (
        <p role="alert" className="mt-1.5 text-xs text-hig-err-text">
          {pairingError}
        </p>
      )}
    </form>
  );

  return (
    <div className="stars h-screen select-text overflow-y-auto p-6 text-left text-ink-primary [@media(max-height:700px)]:p-3">
      <div className="mx-auto max-w-4xl space-y-6 [@media(max-height:700px)]:space-y-3">
        {offlineError && (
          <div
            role="alert"
            data-testid="ds-offline-banner"
            className="flex items-center gap-3 rounded-hig-card border border-hig-err-border bg-hig-err-surface px-4 py-3 text-sm font-semibold text-hig-err-text"
          >
            <AlertTriangle className="h-5 w-5 shrink-0" />
            <span>{offlineError}</span>
          </div>
        )}

        <div className="rounded-hig-card border border-hig-sep-hairline hig-glass p-4 [@media(max-height:700px)]:px-4 [@media(max-height:700px)]:py-3">
          <div className="flex flex-wrap items-center justify-between gap-4 [@media(max-height:700px)]:gap-2.5">
            <div className="min-w-0 flex-1">
              <h1 className="text-2xl font-bold text-ink-primary [@media(max-height:700px)]:text-xl">
                Driver Station Hub
              </h1>
              <p className="mt-1 text-sm text-ink-muted [@media(max-height:700px)]:mt-0.5 [@media(max-height:700px)]:text-xs [@media(max-height:520px)]:hidden">
                Download cached match logs (.wpilog, .hoot) and video, or push DS logs (.wpilog, .wpilogxz, .dslog, .dsevents) to the Cart Hub.
              </p>
              <div className="mt-2.5 flex flex-wrap items-center gap-2 text-xs [@media(max-height:700px)]:mt-1.5">
                <span className="rounded-full border border-hig-sep-subtle bg-hig-inset px-3 py-1 font-mono font-semibold text-hig-ink-secondary">
                  Event: {activeEventDisplay ?? "—"}
                </span>
                <span
                  className={`rounded-full border px-3 py-1 font-mono font-semibold ${
                    activeMatchDisplay
                      ? "border-hig-ok-border bg-hig-ok-surface text-hig-ok-text"
                      : "border-hig-warn-border bg-hig-warn-surface text-hig-warn-text"
                  }`}
                >
                  Active Match: {activeMatchDisplay ?? "Unset (uploads go to Staging Inbox)"}
                </span>
                {autoSyncActive && (
                  <span
                    data-testid="ds-autosync-active-pill"
                    className="inline-flex items-center gap-1.5 rounded-full border border-hig-ok-border bg-hig-ok-surface px-3 py-1 font-mono font-semibold text-hig-ok-text"
                  >
                    <span className="hig-lamp" data-state="safe" aria-hidden />
                    Auto-sync pusher active
                  </span>
                )}
              </div>
              {uploadSummary?.successMessage && (
                <p className="mt-2 text-xs font-bold text-hig-ok-text">
                  {uploadSummary.successMessage}
                </p>
              )}
              {uploadSummary && uploadSummary.errors.length > 0 && (
                <div
                  role="alert"
                  className="mt-2 rounded-hig-sm border border-hig-err-border bg-hig-err-surface px-3 py-2 text-xs text-hig-err-text"
                >
                  <div className="font-bold">
                    {uploadSummary.errors.length} upload error
                    {uploadSummary.errors.length === 1 ? "" : "s"}:
                  </div>
                  <ul className="mt-1 list-disc space-y-0.5 pl-4">
                    {uploadSummary.errors.map((err, idx) => (
                      <li key={`${idx}-${err}`}>{err}</li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <input
                ref={fileInputRef}
                type="file"
                multiple
                accept=".wpilog,.wpilogxz,.dslog,.dsevents"
                onChange={(e) => handleUploadDsLogs(e.target.files)}
                className="hidden"
              />
              <button
                type="button"
                disabled={uploading}
                onClick={handleUploadClick}
                className="flex h-12 items-center gap-2 rounded-hig-control hig-btn-primary px-4 text-sm [@media(max-height:700px)]:h-10 [@media(max-height:700px)]:px-3"
              >
                <Upload className="h-4 w-4" />
                {uploading ? "Uploading..." : "Upload DS logs"}
              </button>
              {!showKioskLink && (
                <>
                  <a
                    href="http://localhost:6768/ascope"
                    target="_blank"
                    rel="noopener noreferrer"
                    aria-label="Open DS AdvantageScope"
                    className="flex h-12 items-center gap-1.5 rounded-hig-control hig-btn-tertiary hig-hover-surface px-3.5 text-sm [@media(max-height:700px)]:h-10 [@media(max-height:700px)]:px-3 [@media(max-height:700px)]:text-xs"
                  >
                    <ExternalLink className="h-4 w-4 shrink-0" />
                    AdvantageScope
                  </a>
                  <a
                    href="http://localhost:6768/logfiles"
                    target="_blank"
                    rel="noopener noreferrer"
                    aria-label="Open local DS logs"
                    className="flex h-12 items-center gap-1.5 rounded-hig-control hig-btn-tertiary hig-hover-surface px-3.5 text-sm [@media(max-height:700px)]:h-10 [@media(max-height:700px)]:px-3 [@media(max-height:700px)]:text-xs"
                  >
                    <ExternalLink className="h-4 w-4 shrink-0" />
                    Local Logs
                  </a>
                </>
              )}
              {showKioskLink && (
                <a
                  href="/"
                  className="flex h-12 items-center gap-2 rounded-hig-control hig-btn-tertiary hig-hover-surface px-4 [@media(max-height:700px)]:h-10 [@media(max-height:700px)]:px-3"
                >
                  <ArrowLeft className="h-5 w-5" />
                  Back to kiosk
                </a>
              )}
            </div>
          </div>

          {pairingRequired &&
            (autoSyncActive ? (
              <details
                ref={pairingDetailsRef}
                className="mt-3 border-t border-border-subtle pt-2.5 [@media(max-height:700px)]:mt-2 [@media(max-height:700px)]:pt-2"
              >
                <summary className="cursor-pointer select-none text-xs font-semibold text-hig-ink-secondary hover:text-hig-ink-primary">
                  Manual browser upload token (background pusher already paired)
                </summary>
                {pairingForm}
              </details>
            ) : (
              pairingForm
            ))}
        </div>

        {/* Search / Filter Input */}
        <div className="flex items-center gap-2 rounded-hig-card border border-hig-sep-hairline hig-glass px-4 py-2.5 [@media(max-height:700px)]:py-1.5">
          <Search className="h-4 w-4 shrink-0 text-hig-ink-tertiary" />
          <input
            type="search"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Filter by match, event, or filename (e.g. Q42, Manor, .wpilog)…"
            aria-label="Filter matches and events"
            className="h-9 min-w-0 flex-1 bg-transparent text-sm text-hig-ink-primary placeholder:text-hig-ink-tertiary outline-none [@media(max-height:700px)]:h-8"
          />
          {searchQuery && (
            <button
              type="button"
              onClick={() => setSearchQuery("")}
              aria-label="Clear filter"
              className="flex h-8 w-8 items-center justify-center rounded-hig-sm text-hig-ink-secondary hig-hover-surface"
            >
              <X className="h-4 w-4" />
            </button>
          )}
        </div>

        {loading && bundles.length === 0 ? (
          <div className="rounded-hig-card border border-hig-sep-hairline hig-glass p-6 text-left text-sm text-ink-muted">
            Loading cached matches...
          </div>
        ) : bundles.length === 0 ? (
          <div className="rounded-hig-card border border-hig-sep-hairline hig-glass p-6 text-left text-sm text-ink-muted">
            No cached matches on this Cart Hub yet.
          </div>
        ) : filteredBundles.length === 0 ? (
          <div className="rounded-hig-card border border-hig-sep-hairline hig-glass p-6 text-left text-sm text-ink-muted">
            No matches match &ldquo;{searchQuery}&rdquo;.
          </div>
        ) : (
          <div className="space-y-4 [@media(max-height:700px)]:space-y-2.5">
            {filteredBundles.map((b) => {
              const logs = b.files.filter(
                (f) =>
                  f.category === "robot_log" ||
                  f.category === "hoot_log" ||
                  f.category === "ds_log"
              );
              const videos = b.files.filter(
                (f) => f.category === "field_video" || f.category === "limelight_video"
              );
              return (
                <div
                  key={b.bundle_id}
                  className="overflow-hidden rounded-hig-card border border-hig-sep-hairline hig-glass"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle bg-inset px-4 py-3 [@media(max-height:700px)]:py-2">
                    <div className="flex items-center gap-3">
                      <span className="rounded-full bg-hig-control px-3 py-1 font-mono text-base font-bold text-hig-ink-primary">
                        {formatMatchDisplayLabel(b.display_name, b.season_year, b.match_type, b.match_number)}
                      </span>
                      <span className="font-semibold text-ink-secondary">{b.event_code}</span>
                      <span className="text-sm text-ink-muted">{formatTime(b.updated_at)}</span>
                    </div>
                    <span className="flex items-center gap-2 text-xs font-bold text-hig-ok-text">
                      <CheckCircle2 className="h-4 w-4" />
                      On cart
                    </span>
                  </div>

                  <div className="divide-y divide-border-subtle">
                    {logs.map((f) => {
                      const lowerName = f.original_filename.toLowerCase();
                      const isWpilogFile =
                        lowerName.endsWith(".wpilog") || lowerName.endsWith(".wpilogxz");
                      const hasEnabledMeta =
                        isWpilogFile &&
                        ((f.wpilog_was_enabled !== null &&
                          f.wpilog_was_enabled !== undefined) ||
                          (f.wpilog_enabled_seconds !== null &&
                            f.wpilog_enabled_seconds !== undefined));
                      const isEnabled =
                        f.wpilog_was_enabled === true ||
                        (f.wpilog_enabled_seconds ?? 0) > 0;
                      const enabledSeconds = f.wpilog_enabled_seconds;
                      const enabledLabel = isEnabled
                        ? enabledSeconds === null || enabledSeconds === undefined
                          ? "Enabled"
                          : enabledSeconds > 0 && enabledSeconds < 0.5
                            ? "Enabled <1s"
                            : `Enabled ${Math.round(enabledSeconds)}s`
                        : "Idle 0s";
                      return (
                        <div
                          key={f.relative_path}
                          className="flex flex-wrap items-center justify-between gap-3 px-4 py-3 [@media(max-height:700px)]:py-2"
                        >
                          <div className="min-w-0">
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="truncate font-mono text-sm font-semibold text-ink-primary">
                                {f.original_filename}
                              </span>
                              {hasEnabledMeta && (
                                <span
                                  className={`rounded-full border px-2 py-0.5 font-mono text-[11px] font-semibold hig-tabular ${
                                    isEnabled
                                      ? "border-hig-ok-border bg-hig-ok-surface text-hig-ok-text"
                                      : "border-hig-sep-subtle bg-hig-inset text-hig-ink-secondary"
                                  }`}
                                >
                                  {enabledLabel}
                                </span>
                              )}
                            </div>
                            <div className="text-xs text-ink-muted">
                              {formatLogLabel(f.category, f.original_filename)}, {formatBytes(f.size_bytes)}
                            </div>
                          </div>
                          <a
                            href={`/api/bundles/${encodeURIComponent(b.bundle_id)}/files/${encodeRelativePath(f.relative_path)}?role=ds`}
                            download={f.original_filename}
                            className="flex h-10 items-center gap-2 rounded-hig-control hig-btn-secondary px-4 text-sm [@media(max-height:700px)]:h-9 [@media(max-height:700px)]:px-3"
                          >
                            <Download className="h-4 w-4" />
                            Download log
                          </a>
                        </div>
                      );
                    })}
                    {videos.map((f) => (
                      <div
                        key={f.relative_path}
                        className="flex flex-wrap items-center justify-between gap-3 px-4 py-3 [@media(max-height:700px)]:py-2"
                      >
                        <div className="min-w-0">
                          <div className="truncate font-mono text-xs text-ink-secondary">
                            {f.original_filename}
                          </div>
                          <div className="text-xs text-ink-muted">
                            {f.category === "field_video" ? "Field video" : "Limelight video"},{" "}
                            {formatBytes(f.size_bytes)}
                          </div>
                        </div>
                        <a
                          href={`/api/bundles/${encodeURIComponent(b.bundle_id)}/files/${encodeRelativePath(f.relative_path)}?role=ds`}
                          download={f.original_filename}
                          className="flex h-10 items-center gap-2 rounded-hig-control hig-btn-tertiary hig-hover-surface px-3 text-xs [@media(max-height:700px)]:h-9"
                        >
                          <Download className="h-4 w-4" />
                          Download video
                        </a>
                      </div>
                    ))}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
