@AGENTS.md

# orch

AGENTS.md (imported above) holds the shared rules and wins on any conflict. Only what it does not say is listed here.

- Keep real CLI calls to a minimum. Each call costs ~13k-20k tokens of plan quota for system prompts alone.
- The pre-commit hook is the full check. Do not also run the full suite by hand before a commit.
