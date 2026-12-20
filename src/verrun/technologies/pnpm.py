"""pnpm projects with a frozen lock and local Vitest."""
from verrun.technologies._js import node_project

__all__ = ["recognise"]
ORDER = 42


def recognise(root, names, read, project, tracked):
    return node_project(root, names, read, project, tracked, lock="pnpm-lock.yaml",
                        install=["pnpm", "install", "--frozen-lockfile"],
                        cache={"PNPM_STORE_DIR": "pnpm", "COREPACK_HOME": "corepack"},
                        outputs=(".pnpm-store/",), config=("pnpm-workspace.yaml",))
