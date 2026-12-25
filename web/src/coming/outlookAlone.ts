import type { ReleaseNumbers } from "../api/api";

/** The release without the figures of its own quarter: only what it expects. */
export const outlookAlone = (release: ReleaseNumbers): ReleaseNumbers => ({
  ...release,
  revenue: null,
  eps_gaap: null,
  eps_non_gaap: null,
});
