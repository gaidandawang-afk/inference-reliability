from pathlib import Path
import re
import unittest

from reliability_harness.environment import Environment


class DeploymentCatalogTests(unittest.TestCase):
    def test_catalog_lists_each_runnable_template_at_its_canonical_path(self):
        deploy = Path(__file__).resolve().parents[1] / "deploy"
        self.assertEqual({p.name for p in deploy.iterdir()}, {"README.md", "images", "templates"})
        index = (deploy / "README.md").read_text(encoding="utf-8")
        listed = set(re.findall(r"\]\((templates/[^)]+\.yaml)\)", index))
        files = [p for p in (deploy / "templates").rglob("*") if p.is_file()]
        self.assertEqual(listed, {p.relative_to(deploy).as_posix() for p in files})
        for path in files:
            with self.subTest(template=path):
                self.assertEqual(len(path.relative_to(deploy / "templates").parts), 3)
                Environment.from_file(path)
