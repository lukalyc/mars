import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./index.css";
import { App } from "./App";
import { startSkyEvents } from "./sky";

startSkyEvents();

// Star parallax: layers follow the mouse left/right and up/down (skipped for reduced motion)
if (!window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
  let frame = 0;
  window.addEventListener("pointermove", (e) => {
    if (e.pointerType !== "mouse" || frame) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      const x = (e.clientX / window.innerWidth) * 2 - 1;
      const y = (e.clientY / window.innerHeight) * 2 - 1;
      const root = document.documentElement.style;
      root.setProperty("--star-px", x.toFixed(3));
      root.setProperty("--star-py", y.toFixed(3));
    });
  });
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>
);
