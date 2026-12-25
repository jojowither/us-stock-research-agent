// First, so that the styles a component imports win over the base ones.
import "./styles/tokens.css";
import "./styles/base.css";

import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { Outdated } from "./Outdated";

const root = document.getElementById("root");
if (root === null) throw new Error("index.html has no #root");
createRoot(root).render(
  <StrictMode>
    <Outdated>
      <App />
    </Outdated>
  </StrictMode>,
);
