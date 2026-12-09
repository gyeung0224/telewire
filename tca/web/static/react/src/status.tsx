import { createRoot } from "react-dom/client";

function StatusBadge() {
  const connected = true; // fake for now
  return (
    <span style={{
      display: "inline-block",
      padding: "2px 8px",
      borderRadius: 999,
      fontSize: 12,
      border: "1px solid currentColor",
    }}>
      {connected ? "Connected" : "Disconnected"}
    </span>
  );
}

const el = document.getElementById("react-status");
if (el) createRoot(el).render(<StatusBadge />);
