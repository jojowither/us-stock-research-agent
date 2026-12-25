import { App } from "./App";
import { ComingPage } from "./coming/ComingPage";
import { isComing } from "./coming/choices";

/** The page that the address names. A link from one to the other loads it anew, so the browser
 * itself takes care of back and forward between them. */
export function Page() {
  return isComing(window.location.search) ? <ComingPage /> : <App />;
}
