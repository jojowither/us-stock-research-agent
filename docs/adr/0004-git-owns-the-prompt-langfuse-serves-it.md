# The agent's instructions live in git; Langfuse serves a copy of them

The agent's instructions (its system prompt) are a file in this repository and change only through a reviewed PR. When a change merges to `main`, CI pushes the file to Langfuse as a new prompt version labelled `production`. At run time the agent fetches the `production` version from Langfuse, so every trace links to the exact prompt version it ran with; if the fetch fails, or Langfuse is not configured, it uses the repository's copy and marks the trace as a fallback.

## Considered Options

- **Langfuse owns the prompt**: edit and promote versions in the Langfuse UI, keep only a fallback in code. Prompt changes skip code review and the fallback drifts from what is live.
- **Git only, no Langfuse prompt management**: record a version or hash in trace metadata. Simplest, but gives up Langfuse's prompt versions and their link to traces, which slice 4's evaluation compares.

## Consequences

- `main` is the live prompt. Rolling back is `git revert`; promoting or relabelling a version in the Langfuse UI is not supported and would be overwritten by the next merge.
- CI holds a Langfuse secret key, used only by the push on `main`; pull request checks need no Langfuse credentials.
- Only the instructions are managed this way. Output-field descriptions and MCP tool descriptions also steer the model but stay in code, traceable through the git commit recorded on each trace.
- A trace made with the fallback copy has no prompt version link, so comparisons by prompt version leave those runs out.
