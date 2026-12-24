"""Read the code of a Python test file once, the same way for the unittest and the pytest proposal."""
import ast


def parse(text):
    """The parsed module, or None when the text is not Python. Only parsed code counts as evidence."""
    try:
        return ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return None


def imports(tree, package):
    """True when code anywhere in tree imports package, or a module inside it, by its absolute name."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(item.name.split(".")[0] == package for item in node.names):
            return True
        if isinstance(node, ast.ImportFrom) and not node.level and (node.module or "").split(".")[0] == package:
            return True
    return False
