import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import { sanitizeAuthDrafts } from "./lib/loginDraft";
import "./styles/global.css";
import "./styles/accounts.css";
import "./styles/overlay-buttons.css";
import "./styles/tables.css";
import "./styles/buttons.css";

sanitizeAuthDrafts();

const container = document.getElementById("root");
if (!container) {
  throw new Error("找不到 #root 挂载点。");
}

createRoot(container).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
