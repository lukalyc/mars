import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { installTapMarks } from "./tapMark";
import "./index.css";
import { App } from "./App";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>
);

installTapMarks();
