import type { ValidationReport } from "../api/api";
import body from "./validation-report.json?raw";

/** An invented Validation Report. tests/test_shared_web_files.py checks that the API could send
 * it. */
export const madeUpReport = (changes: Partial<ValidationReport> = {}): ValidationReport => ({
  ...JSON.parse(body),
  ...changes,
});
