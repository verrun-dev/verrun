# Workflow

A task is refined, its scope approved by the owner, given a regression test that fails first (RED), implemented,
checked (GREEN: every Verrun test), reviewed independently and approved by the owner. A local commit on
`verrun/ID` in this repository is the last step. The owner reads that branch and merges it; a task never merges
and never pushes.
