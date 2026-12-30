"""Remedies shared by plan validation and clients displaying a saved stop."""

REMEDIES = {
    "milestone_order": (
        "Number the milestones in delivery order. For each dependency, name the earlier milestone "
        "it needs, for example 'Milestone 2 depends on milestone 1'."
    ),
    "feature_note_replaced": (
        "Use the latest part that wrote CHANGELOG.md as the source, or omit CHANGELOG.md from "
        "the file lists if the project adds release notes automatically."
    ),
}
