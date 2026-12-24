# Real Share Prices never enter git; the evaluation uses synthetic ones

Share Prices come from Tiingo's free plan, whose licence is "Internal Use Only": the data is for the developer's own use and may not be shown or shared with anyone else. This repository is public, so no real Share Price, Adjusted Close, opening price or volume is ever committed: not in test samples, not in the evaluation snapshot, not in logs kept in git. The Golden Dataset's price questions run on a committed file of synthetic Share Prices, marked as synthetic, that is loaded only into the evaluation database.

## Considered Options

- **Switch to a source whose licence allows public display.** Deferred: Tiingo is the source this slice sets out to learn, and nothing is shown to anyone else until the deployment slice.
- **Commit a real Tiingo snapshot, as with the SEC data.** Rejected: it breaks the licence, and once in git history it is hard to remove.

## Consequences

- Price questions in the evaluation check that the agent picks and reads the price tools correctly, not that real prices are right; real prices are checked by hand in real-model runs, whose output stays out of git.
- The deployment slice cannot serve Tiingo Share Prices to other people as things stand. Its grill must choose: a paid Tiingo plan, another source, or a deployment without prices.
