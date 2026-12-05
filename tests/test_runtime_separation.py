import ast
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class RuntimeSeparationTests(unittest.TestCase):
    def _tree(self, relative_path):
        source = (ROOT / relative_path).read_text(encoding="utf-8")
        return ast.parse(source)

    def test_api_lifespan_does_not_start_background_consumers(self):
        tree = self._tree("app/main.py")
        lifespan = next(
            node for node in tree.body
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "lifespan"
        )
        referenced_names = {
            node.id for node in ast.walk(lifespan) if isinstance(node, ast.Name)
        }
        self.assertNotIn("watcher_loop", referenced_names)
        self.assertNotIn("dp", referenced_names)
        self.assertNotIn("bot", referenced_names)

    def test_dedicated_worker_owns_background_consumers(self):
        tree = self._tree("app/worker_main.py")
        referenced_names = {
            node.id for node in ast.walk(tree) if isinstance(node, ast.Name)
        }
        self.assertIn("watcher_loop", referenced_names)
        self.assertIn("dp", referenced_names)
        attribute_names = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
        self.assertIn("start_polling", attribute_names)


if __name__ == "__main__":
    unittest.main()
