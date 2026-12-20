# Workflow

The owner approves the refined scope, including any exact changes to existing test lines.

- For a behavior gap in existing code, demonstrate a failing assertion in the selected suite (RED) before the fix.
- Use GREEN-only for documentation and new declarations that tests cannot load before implementation.
- For a behavior-preserving refactor, use GREEN-only. Identify the contracts to preserve and add characterization
  tests where needed. These tests should pass on the original code as well as the refactored code.

Every route runs the complete Verrun suite (GREEN), receives independent review and needs final approval.
The task ends with a local commit on `verrun/ID`. The owner reviews and merges the branch. The task never pushes or merges.
