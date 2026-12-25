// First, so that the styles a component imports win over the base ones.
import "./styles/tokens.css";
import "./styles/base.css";

import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { Outdated } from "./Outdated";
import { Page } from "./Page";

const root = document.getElementById("root");
if (root === null) throw new Error("index.html has no #root");
createRoot(root).render(
  <StrictMode>
    <Outdated>
      <Page />
    </Outdated>
  </StrictMode>,
);
