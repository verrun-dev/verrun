"""npm projects with a frozen dependency tree and local Vitest."""
from verrun.technologies._js import node_project

__all__ = ["recognise"]
ORDER = 41


def recognise(root, names, read, project, tracked):
    files = names if tracked is None else tracked
    lock = "npm-shrinkwrap.json" if "npm-shrinkwrap.json" in files else "package-lock.json"
    return node_project(root, names, read, project, tracked, lock=lock,
                        install=["npm", "ci"], cache={"NPM_CONFIG_CACHE": "npm"})
