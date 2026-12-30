"""Count unified changes and identify additions to the project changelog."""
import re


def changes(diff_text):
    return scan(diff_text)[0]


def scan(diff_text):
    """Files and line counts of a unified diff, read from its hunk headers: language-agnostic and exact."""
    files, current, old_left, new_left, previous = [], None, 0, 0, ""
    changelog = False
    for line in diff_text.split("\n"):
        if old_left or new_left:
            if line.startswith("\\"):
                continue
            if line.startswith("+"):
                if current["path"] == "CHANGELOG.md" and line[1:].strip(" \t#*-"):
                    changelog = True
                current["added"] += 1
                new_left -= 1
            elif line.startswith("-"):
                current["removed"] += 1
                old_left -= 1
            else:
                old_left, new_left = old_left - 1, new_left - 1
        elif (line in ("new file mode 100644", "deleted file mode 100644", "deleted file mode 100755")
              and (header := re.fullmatch(r"diff --git a/(.*) b/\1", previous))):
            # A change to an empty file may have only the Git header and no hunk.
            current = {"path": header[1], "added": 0, "removed": 0, "new": line.startswith("new")}
            if not current["new"]:
                current["deleted"] = True
            files.append(current)
        elif line.startswith("+++ ") and previous.startswith("--- "):
            new = previous[4:] == "/dev/null"
            name = (line[4:] if line[4:] != "/dev/null" else previous[4:]).split("\t")[0]
            path = re.sub(r"^[ab]/", "", name)
            if current and current["path"] == path and (current["new"] or current.get("deleted")):
                continue  # already counted the Git mode header
            current = {"path": path, "added": 0, "removed": 0, "new": new}
            if line[4:] == "/dev/null":
                current["deleted"] = True
            files.append(current)
        elif current and (match := re.match(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@", line)):
            old_left = int(match.group(1) or 1)
            new_left = int(match.group(2) or 1)
        previous = line
    return files, changelog
