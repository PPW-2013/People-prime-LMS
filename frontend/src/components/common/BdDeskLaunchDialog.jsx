import { useEffect, useRef } from "react";
import { APPROVED_BD_DESK_URL } from "./ExternalTrainingViewer";

/**
 * BdDeskLaunchDialog
 *
 * Centered modal for launching the approved BD Desk external training URL
 * in a new browser tab across Admin, Trainer, and Learner portals.
 * Displays strictly the four approved text elements, traps keyboard focus,
 * restores focus to the triggering element on close, and calls window.open()
 * synchronously inside the click handler with noopener,noreferrer.
 */
export default function BdDeskLaunchDialog({ open, url, onClose }) {
  const normalizedUrl = (url || "").trim();
  const isApproved = normalizedUrl === APPROVED_BD_DESK_URL;
  const closeBtnRef = useRef(null);
  const openBtnRef = useRef(null);
  const previousFocusRef = useRef(null);

  useEffect(() => {
    if (!open || !isApproved) return undefined;

    previousFocusRef.current = document.activeElement;
    if (openBtnRef.current) {
      openBtnRef.current.focus();
    }

    const handleKeyDown = (e) => {
      if (e.key === "Escape" && onClose) {
        e.preventDefault();
        onClose();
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

  const handleOpenNewTab = () => {
    window.open(APPROVED_BD_DESK_URL, "_blank", "noopener,noreferrer");
    if (onClose) {
      onClose();
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="bd-desk-launch-title"
      onClick={(e) => {
        if (e.target === e.currentTarget && onClose) {
          onClose();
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
          onClick={onClose}
          style={{
            position: "absolute",
            top: "10px",
            right: "12px",
            background: "transparent",
            border: "none",
            fontSize: "20px",
            lineHeight: 1,
            color: "var(--text-secondary, #64748b)",
            cursor: "pointer",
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

        <button
          ref={openBtnRef}
          type="button"
          className="btn btn-primary"
          onClick={handleOpenNewTab}
          style={{
            fontSize: "14px",
            fontWeight: "600",
            padding: "10px 22px",
          }}
        >
          Open in a new tab
        </button>
      </div>
    </div>
  );
}
