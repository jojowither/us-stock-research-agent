# Evaluation runs the instructions under review, not Langfuse's production prompt

An evaluation run always uses the instructions file in the checked-out commit and never fetches the `production` prompt from Langfuse. The point of a pull request's evaluation is to judge the instructions that pull request would ship, and under ADR 0004 those reach Langfuse only after merging to `main`. Each run records the git commit and a hash of the instructions in its metadata, and runs are compared by commit rather than by Langfuse prompt version.

## Considered Options

- **Push the candidate prompt to Langfuse under a per-PR label before evaluating**, so evaluation traces link to a prompt version. Rejected: every pull request, merged or not, would leave a prompt version behind, and the prompt history would stop matching `main`'s history, which is what ADR 0004 relies on.
- **A separate Langfuse project for evaluation**, so the pull request job's key cannot touch the production prompt. Rejected as one more project to look at; the job uses the main project's key instead, under ADR 0004's rule that only the push on `main` writes prompts.

## Consequences

- Evaluation traces carry no Langfuse prompt version link, like ADR 0004's fallback traces. Langfuse's prompt-version views do not show evaluation runs; the dataset run's metadata identifies the instructions instead.
