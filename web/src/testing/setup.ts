import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

afterEach(() => {
  // Testing Library does this itself only where the test functions are global.
  cleanup();
  // The page keeps the reader's choices in its address.
  window.history.replaceState(null, "", "/");
});
