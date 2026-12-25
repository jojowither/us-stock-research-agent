import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

// Testing Library does this itself only where the test functions are global.
afterEach(cleanup);
