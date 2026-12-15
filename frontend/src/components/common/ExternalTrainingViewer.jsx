import { useState } from "react";

export const APPROVED_BD_DESK_URL =
  "https://people-prime-bd-desk-preview.mehertalentdesk.workers.dev/training";

/**
 * ExternalTrainingViewer
 *
 * Embedded viewer for approved external web training materials (BD Desk Training).
 * - Validates that the URL matches the fixed approved HTTPS URL (never renders arbitrary URLs).
 * - Displays a loading indicator while the iframe loads.
 * - Provides an "Open in New Tab" fallback if the external site blocks iframe embedding.
 * - Preserves browser iframe security restrictions via sandbox attributes.
 */
export default function ExternalTrainingViewer({ url, title = "BD Desk Training", onBack = null }) {
  const [iframeLoaded, setIframeLoaded] = useState(false);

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

  return (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        width: "100%",
        height: "100%",
        minHeight: "600px",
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

        <a
          href={normalizedUrl}
          target="_blank"
          rel="noopener noreferrer"
          className="btn btn-secondary"
          style={{
            fontSize: "12px",
            padding: "5px 12px",
            textDecoration: "none",
            display: "inline-flex",
            alignItems: "center",
            gap: "6px",
          }}
        >
          Open in New Tab ↗
        </a>
      </div>

      {/* Fallback notice */}
      <div
        style={{
          padding: "6px 16px",
          fontSize: "11px",
          color: "var(--text-secondary, #64748b)",
          backgroundColor: "var(--bg-secondary, #f8fafc)",
          borderBottom: "1px solid var(--border-color, #e2e8f0)",
        }}
      >
        If the embedded training does not display due to browser or site framing policies, use{" "}
        <a href={normalizedUrl} target="_blank" rel="noopener noreferrer" style={{ fontWeight: "600" }}>
          Open in New Tab
        </a>
        .
      </div>

      {/* Iframe Container */}
      <div style={{ position: "relative", flex: 1, minHeight: "540px", backgroundColor: "#ffffff" }}>
        {!iframeLoaded && (
          <div
            role="status"
            style={{
              position: "absolute",
              inset: 0,
              display: "flex",
              flexDirection: "column",
              alignItems: "center",
              justifyContent: "center",
              gap: "10px",
              backgroundColor: "var(--bg-secondary, #f8fafc)",
              zIndex: 1,
            }}
          >
            <div className="spinner"></div>
            <span style={{ fontSize: "13px", color: "var(--text-secondary, #64748b)" }}>
              Loading {title}...
            </span>
          </div>
        )}
        <iframe
          src={normalizedUrl}
          title={title}
          onLoad={() => setIframeLoaded(true)}
          sandbox="allow-scripts allow-same-origin allow-forms allow-popups"
          referrerPolicy="no-referrer"
          style={{
            width: "100%",
            height: "100%",
            minHeight: "540px",
            border: "none",
            display: "block",
          }}
        />
      </div>
    </div>
  );
}
