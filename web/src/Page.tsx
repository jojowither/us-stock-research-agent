import { App } from "./App";
import { AskPage } from "./ask/AskPage";
import { ComingPage } from "./coming/ComingPage";
import { ValidationPage } from "./validation/ValidationPage";

/** The page that the address names. A link from one to the other loads it anew, so the browser
 * itself takes care of back and forward between them. */
export function Page() {
  switch (new URLSearchParams(window.location.search).get("page")) {
    case "coming":
      return <ComingPage />;
    case "validation":
      return <ValidationPage />;
    case "ask":
      return <AskPage />;
    default:
      return <App />;
  }
}
