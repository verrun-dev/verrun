"""Writes the golden prompt files from the engine's present prompt wording.

    python3 -B tests/write_golden_prompts.py [FOLDER]

test_prompts.py pins every model prompt byte for byte in tests/golden/prompts. When a change of the wording is
meant, this writes what the engine builds now: the same synthetic tasks through the same fixture, so no person and
no model types an expectation. It prints the name of each file it wrote or removed, and nothing when every file
was current. FOLDER is tests/golden/prompts unless another is named.

Read the diff before committing it: the files then agree with the code, which does not say that the new wording is
right.
"""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_prompts


def write(directory=test_prompts.GOLDEN):
    """Makes the directory hold exactly one current file per variant. Returns the names that changed, sorted."""
    fixture = test_prompts.PromptFixture("render")
    fixture.setUp()
    try:
        wanted = {f"{name}.txt": fixture.render(name) for name in test_prompts.VARIANTS}
    finally:
        fixture.doCleanups()
    directory.mkdir(parents=True, exist_ok=True)
    changed = []
    for path in sorted(directory.glob("*.txt")):
        if path.name not in wanted:
            path.unlink()
            changed.append(path.name)
    for name, content in wanted.items():
        path = directory / name
        if not path.is_file() or path.read_bytes() != content:
            path.write_bytes(content)
            changed.append(name)
    return sorted(changed)


if __name__ == "__main__":
    for changed_name in write(*(Path(argument) for argument in sys.argv[1:2])):
        print(changed_name)
