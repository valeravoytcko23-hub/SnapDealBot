import ast
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class RuntimeSeparationTests(unittest.TestCase):
    def _tree(self, relative_path):
        source = (ROOT / relative_path).read_text(encoding="utf-8")
        return ast.parse(source)

    def test_free_web_lifespan_starts_background_consumers(self):
        tree = self._tree("app/main.py")
        lifespan = next(
            node for node in tree.body
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "lifespan"
        )
        referenced_names = {
            node.id for node in ast.walk(lifespan) if isinstance(node, ast.Name)
        }
        self.assertIn("blockchain_watcher_supervisor", referenced_names)
        self.assertIn("telegram_polling_supervisor", referenced_names)
        self.assertIn("dp", referenced_names)
        self.assertIn("bot", referenced_names)
        attribute_names = {node.attr for node in ast.walk(lifespan) if isinstance(node, ast.Attribute)}
        self.assertIn("init_client", attribute_names)
        self.assertNotIn("init_wallet", attribute_names)

    def test_free_runtime_fails_closed_outside_testnet_or_with_payouts_enabled(self):
        source = (ROOT / "app/main.py").read_text(encoding="utf-8")
        self.assertIn('settings.TON_NETWORK.strip().lower() != "testnet"', source)
        self.assertIn("settings.WALLET_CUSTODY_ENABLED or settings.PAYOUT_AUTOMATION_ENABLED", source)

    def test_free_render_blueprint_has_no_paid_worker_or_signing_secret(self):
        blueprint = (ROOT / "render.yaml").read_text(encoding="utf-8")
        self.assertNotIn("type: worker", blueprint)
        self.assertNotIn("ESCROW_MNEMONIC", blueprint)

    def test_read_only_ton_client_does_not_load_signing_material(self):
        tree = self._tree("app/ton_service.py")
        service = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "TonService")
        init_client = next(node for node in service.body if isinstance(node, ast.FunctionDef) and node.name == "init_client")
        names = {node.id for node in ast.walk(init_client) if isinstance(node, ast.Name)}
        self.assertNotIn("ESCROW_MNEMONIC", names)
        self.assertNotIn("WalletV4R2", names)

    def test_api_wallet_address_is_public_config_not_lazy_signer_init(self):
        tree = self._tree("app/ton_service.py")
        service = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "TonService")
        escrow_property = next(node for node in service.body if isinstance(node, ast.FunctionDef) and node.name == "escrow_address")
        names = {node.id for node in ast.walk(escrow_property) if isinstance(node, ast.Name)}
        self.assertNotIn("init_wallet", names)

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
