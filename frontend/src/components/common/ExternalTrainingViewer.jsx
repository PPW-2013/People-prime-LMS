import { useState } from "react";
import { apiClient } from "../../services/api";

export const APPROVED_BD_DESK_URL =
  "https://people-prime-bd-desk-preview.mehertalentdesk.workers.dev/training";

/**
 * ExternalTrainingViewer
 *
 * Launch view for approved external web training materials (BD Desk Training).
 * - Validates that the base URL matches the fixed approved HTTPS URL (never opens arbitrary URLs).
 * - When moduleId is provided, requests a signed launch URL from POST /api/modules/{moduleId}/bd-desk-launch/
 *   and opens it in a new browser tab with noopener,noreferrer.
 * - Preserves Back navigation and keeps the original LMS tab open.
 */
export default function ExternalTrainingViewer({
  url,
  title = "BD Desk Training",
  moduleId = null,
  onBack = null,
}) {
  const [launching, setLaunching] = useState(false);
  const [launchError, setLaunchError] = useState(null);

  const normalizedUrl = (url || "").trim();
  const isApprovedUrl = normalizedUrl === APPROVED_BD_DESK_URL;

  if (!isApprovedUrl) {
    return (
      <div
        style={{
          padding: "32px",
          textAlign: "center",
          color: "var(--text-secondary)",
          backgroundColor: "var(--bg-secondary, #f8fafc)",
          borderRadius: "8px",
          border: "1px solid var(--border-color, #e2e8f0)",
        }}
      >
        <p style={{ margin: 0, fontSize: "14px", fontWeight: "600", color: "var(--status-error)" }}>
          External training URL is not in the approved allowlist.
        </p>
      </div>
    );
  }

  const isApprovedLaunchUrl = (candidateUrl) => {
    try {
      const approved = new URL(APPROVED_BD_DESK_URL);
      const parsed = new URL(candidateUrl);
      return (
        parsed.protocol === "https:" &&
        parsed.origin === approved.origin &&
        parsed.hostname === approved.hostname &&
        parsed.port === approved.port &&
        parsed.pathname === approved.pathname
      );
    } catch {
      return false;
    }
  };

  const handleOpenTraining = async () => {
    if (launching) return;
    setLaunchError(null);

    if (!moduleId) {
      window.open(normalizedUrl, "_blank", "noopener,noreferrer");
      return;
    }

    // Open blank tab synchronously inside the click handler to avoid popup blockers
    const popup = window.open("", "_blank");
    if (popup) {
      popup.opener = null;
    }

    setLaunching(true);
    try {
      const res = await apiClient(`/modules/${moduleId}/bd-desk-launch/`, {
        method: "POST",
      });
      const targetUrl = (res?.launch_url || "").trim();
      if (!isApprovedLaunchUrl(targetUrl)) {
        if (popup && !popup.closed) popup.close();
        setLaunchError("Received an unapproved launch URL from the server.");
        return;
      }
      if (popup && !popup.closed) {
        popup.location.replace(targetUrl);
      } else {
        window.open(targetUrl, "_blank", "noopener,noreferrer");
      }
    } catch (err) {
      if (popup && !popup.closed) popup.close();
      setLaunchError(err.message || "Unable to start BD Desk training session. Please try again.");
    } finally {
      setLaunching(false);
    }
  };

  return (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        width: "100%",
        height: "100%",
        minHeight: "420px",
        backgroundColor: "var(--bg-card, #ffffff)",
        border: "1px solid var(--border-color, #e2e8f0)",
        borderRadius: "8px",
        overflow: "hidden",
      }}
    >
      {/* Viewer Header */}
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          gap: "12px",
          flexWrap: "wrap",
          padding: "10px 16px",
          backgroundColor: "var(--bg-secondary, #f8fafc)",
          borderBottom: "1px solid var(--border-color, #e2e8f0)",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: "10px", minWidth: 0 }}>
          {onBack && (
            <button
              type="button"
              className="btn btn-secondary"
              onClick={onBack}
              style={{ fontSize: "12px", padding: "4px 10px" }}
            >
              ← Back
            </button>
          )}
          <span className="badge badge-info" style={{ fontSize: "11px" }}>
            External Web Training
          </span>
          <strong
            style={{
              fontSize: "13px",
              color: "var(--text-main, #0f172a)",
              whiteSpace: "nowrap",
              overflow: "hidden",
              textOverflow: "ellipsis",
            }}
          >
            {title}
          </strong>
        </div>
      </div>

      {/* Primary Launch Section */}
      <div
        style={{
          flex: 1,
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          justifyContent: "center",
          textAlign: "center",
          padding: "40px 24px",
          gap: "16px",
        }}
      >
        <div style={{ fontSize: "40px", lineHeight: 1 }} aria-hidden="true">
          🌐
        </div>
        <h3
          style={{
            margin: 0,
            fontSize: "18px",
            fontWeight: "600",
            color: "var(--text-main, #0f172a)",
          }}
        >
          {title}
        </h3>
        <p
          style={{
            margin: 0,
            maxWidth: "480px",
            fontSize: "13px",
            lineHeight: "1.6",
            color: "var(--text-secondary, #64748b)",
          }}
        >
          This external training module opens in a separate browser tab. Your People Prime LMS session
          will remain open in this tab so you can return at any time.
        </p>

        {launchError && (
          <div
            className="alert alert-error"
            role="alert"
            style={{ maxWidth: "480px", fontSize: "12px", padding: "8px 12px" }}
          >
            {launchError}
          </div>
        )}

        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: "12px",
            flexWrap: "wrap",
            justifyContent: "center",
            marginTop: "6px",
          }}
        >
          <button
            type="button"
            className="btn btn-primary"
            onClick={handleOpenTraining}
            disabled={launching}
            style={{
              fontSize: "14px",
              fontWeight: "600",
              padding: "10px 22px",
              display: "inline-flex",
              alignItems: "center",
              gap: "8px",
            }}
          >
            {launching ? "Opening..." : "Open"}
          </button>
          {onBack && (
            <button
              type="button"
              className="btn btn-secondary"
              onClick={onBack}
              style={{ fontSize: "13px", padding: "10px 16px" }}
            >
              ← Back
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
