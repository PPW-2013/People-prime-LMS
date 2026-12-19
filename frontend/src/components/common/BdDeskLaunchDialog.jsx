import { useEffect, useRef, useState } from "react";
import { apiClient } from "../../services/api";
import { APPROVED_BD_DESK_URL } from "./ExternalTrainingViewer";

function isApprovedSignedLaunchUrl(candidateUrl) {
  try {
    const approved = new URL(APPROVED_BD_DESK_URL);
    const parsed = new URL(candidateUrl);
    return (
      parsed.protocol === "https:" &&
      parsed.origin === approved.origin &&
      parsed.hostname === approved.hostname &&
      parsed.port === approved.port &&
      parsed.pathname === approved.pathname &&
      Boolean(parsed.searchParams.get("launch_token"))
    );
  } catch {
    return false;
  }
}

/**
 * BdDeskLaunchDialog
 *
 * Centered modal for launching the approved BD Desk external training URL
 * in a new browser tab across Admin, Trainer, and Learner portals.
 * Displays the approved prompt elements, traps keyboard focus, restores focus
 * on close, and opens the new tab synchronously inside the click handler to
 * avoid popup blockers. When moduleId is provided (assigned Learner portal),
 * requests an LMS-signed launch URL from POST /api/modules/{moduleId}/bd-desk-launch/
 * and navigates the opened tab to the signed URL.
 */
export default function BdDeskLaunchDialog({ open, url, moduleId = null, onClose }) {
  const normalizedUrl = (url || "").trim();
  const isApproved = normalizedUrl === APPROVED_BD_DESK_URL;
  const closeBtnRef = useRef(null);
  const openBtnRef = useRef(null);
  const previousFocusRef = useRef(null);
  const launchingRef = useRef(false);

  const [launching, setLaunching] = useState(false);
  const [launchError, setLaunchError] = useState(null);

  const handleClose = () => {
    if (launchingRef.current) return;
    setLaunchError(null);
    if (onClose) {
      onClose();
    }
  };

  useEffect(() => {
    if (!open || !isApproved) return undefined;

    previousFocusRef.current = document.activeElement;
    if (openBtnRef.current) {
      openBtnRef.current.focus();
    }

    const handleKeyDown = (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        if (!launchingRef.current) {
          setLaunchError(null);
          if (onClose) onClose();
        }
        return;
      }
      if (e.key === "Tab") {
        const focusables = [closeBtnRef.current, openBtnRef.current].filter(Boolean);
        if (focusables.length < 2) return;
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }
    };

    window.addEventListener("keydown", handleKeyDown);
    return () => {
      window.removeEventListener("keydown", handleKeyDown);
      if (previousFocusRef.current && typeof previousFocusRef.current.focus === "function") {
        previousFocusRef.current.focus();
      }
    };
  }, [open, isApproved, onClose]);

  if (!open || !isApproved) return null;

  const handleOpenNewTab = async () => {
    if (launchingRef.current) return;
    setLaunchError(null);

    if (!moduleId) {
      window.open(APPROVED_BD_DESK_URL, "_blank", "noopener,noreferrer");
      handleClose();
      return;
    }

    // Open blank tab synchronously inside the click handler to avoid popup blockers
    const popup = window.open("", "_blank");
    if (!popup) {
      setLaunchError("Your browser blocked the new tab. Please allow popups for this site and try again.");
      return;
    }
    popup.opener = null;

    launchingRef.current = true;
    setLaunching(true);
    try {
      const res = await apiClient(`/modules/${moduleId}/bd-desk-launch/`, {
        method: "POST",
      });
      const targetUrl = (res?.launch_url || "").trim();
      if (!isApprovedSignedLaunchUrl(targetUrl)) {
        if (!popup.closed) popup.close();
        setLaunchError("Received an unapproved launch URL from the server.");
        return;
      }
      if (popup.closed) {
        setLaunchError("The new tab was closed before training finished loading. Please try again.");
        return;
      }
      popup.location.replace(targetUrl);
      launchingRef.current = false;
      setLaunching(false);
      setLaunchError(null);
      if (onClose) {
        onClose();
      }
    } catch (err) {
      if (!popup.closed) popup.close();
      setLaunchError(err?.message || "Unable to start BD Desk training session. Please try again.");
    } finally {
      launchingRef.current = false;
      setLaunching(false);
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="bd-desk-launch-title"
      onClick={(e) => {
        if (e.target === e.currentTarget) {
          handleClose();
        }
      }}
      style={{
        position: "fixed",
        inset: 0,
        backgroundColor: "rgba(15, 23, 42, 0.55)",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        zIndex: 10050,
        padding: "20px",
      }}
    >
      <div
        onClick={(e) => e.stopPropagation()}
        style={{
          position: "relative",
          width: "100%",
          maxWidth: "420px",
          backgroundColor: "var(--bg-card, #ffffff)",
          border: "1px solid var(--border-color, #e2e8f0)",
          borderRadius: "10px",
          boxShadow: "0 20px 35px rgba(15, 23, 42, 0.22)",
          padding: "32px 28px 28px 28px",
          textAlign: "center",
        }}
      >
        <button
          ref={closeBtnRef}
          type="button"
          aria-label="Close"
          onClick={handleClose}
          disabled={launching}
          style={{
            position: "absolute",
            top: "10px",
            right: "12px",
            background: "transparent",
            border: "none",
            fontSize: "20px",
            lineHeight: 1,
            color: "var(--text-secondary, #64748b)",
            cursor: launching ? "not-allowed" : "pointer",
            padding: "4px 6px",
          }}
        >
          &times;
        </button>

        <h3
          id="bd-desk-launch-title"
          style={{
            margin: "0 0 10px 0",
            fontSize: "20px",
            fontWeight: "700",
            color: "var(--text-main, #0f172a)",
          }}
        >
          BD Desk Training
        </h3>

        <p
          style={{
            margin: "0 0 6px 0",
            fontSize: "15px",
            fontWeight: "600",
            color: "var(--text-main, #1e293b)",
          }}
        >
          Ready to start?
        </p>

        <p
          style={{
            margin: "0 0 22px 0",
            fontSize: "14px",
            color: "var(--text-secondary, #64748b)",
          }}
        >
          Click below
        </p>

        {launchError && (
          <div
            className="alert alert-error"
            role="alert"
            style={{
              marginBottom: "16px",
              fontSize: "12px",
              padding: "8px 12px",
              textAlign: "left",
            }}
          >
            {launchError}
          </div>
        )}

        <button
          ref={openBtnRef}
          type="button"
          className="btn btn-primary"
          onClick={handleOpenNewTab}
          disabled={launching}
          style={{
            fontSize: "14px",
            fontWeight: "600",
            padding: "10px 22px",
          }}
        >
          {launching ? "Opening..." : "Open in a new tab"}
        </button>
      </div>
    </div>
  );
}
