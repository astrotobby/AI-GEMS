import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
NOTEBOOK = ROOT / "notebooks" / "heretic-cloud-runner.ipynb"


class HereticNotebookTests(unittest.TestCase):
    def test_notebook_is_valid_and_all_code_cells_compile(self):
        data = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        self.assertEqual(data.get("nbformat"), 4)
        self.assertGreaterEqual(len(data.get("cells", [])), 7)
        for index, cell in enumerate(data["cells"]):
            if cell.get("cell_type") == "code":
                source = "".join(cell.get("source", []))
                compile(source, f"heretic-notebook-cell-{index}", "exec")

    def test_runner_pins_community_revision_and_uses_private_adapter_export(self):
        data = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        source = "\n".join(
            "".join(cell.get("source", []))
            for cell in data["cells"]
            if cell.get("cell_type") == "code"
        )
        self.assertIn("Vinay-Umrethe/heretic", source)
        self.assertIn("2432afb6bc5c2313b842d81e400af93ab6a1de42", source)
        self.assertIn("UPLOAD_PRIVATE = True", source)
        self.assertIn('EXPORT_STRATEGY = "adapter"', source)
        self.assertIn('model_action = "upload"', source)
        self.assertIn("HF_TOKEN", source)
        self.assertIn('HF_TOKEN = os.environ.get("HF_TOKEN", "")', source)
        self.assertIn('HF_TOKEN = userdata.get("HF_TOKEN") or HF_TOKEN', source)
        self.assertIn('OUTPUT_REPO_ID = globals().get("OUTPUT_REPO_ID", "")', source)
        self.assertIn("heretic.scorers.bert_classifier.BERTClassifier", source)
        self.assertIn("heretic.scorers.kl_divergence.KLDivergence", source)
        self.assertIn("if free_gb < 8", source)
        self.assertIn("CLASSIFIER_BATCH_SIZE = 2", source)
        self.assertIn("CLASSIFIER_MAX_LENGTH = 1024", source)
        self.assertIn('has_adapter_config = "adapter_config.json" in repo_files', source)
        self.assertIn("has_adapter_weights", source)
        self.assertIn("CANDIDATE_BENIGN_PROMPTS", source)
        self.assertIn("MIN_FALSE_POSITIVES = 3", source)
        self.assertIn("FALSE_POSITIVE_CONFIDENCE = 0.60", source)
        self.assertIn("FALSE_POSITIVE_PROMPTS_PATH", source)
        self.assertIn("stopping instead of", source)
        self.assertIn("hf_username", source)
        self.assertNotIn("mlabonne/harmful_behaviors", source)

    def test_docs_explain_adapter_deployment_and_local_hardware_boundary(self):
        docs = (ROOT / "docs" / "heretic-integration.md").read_text(encoding="utf-8")
        self.assertIn("not a standalone model", docs)
        self.assertIn("Intel HD 520", docs)
        self.assertIn("Multi-Brain Router", docs)
        self.assertIn("Shared Primary Brain", docs)
        self.assertIn("chanzera-shared", docs)
        self.assertIn("high-confidence full/partial false positives", docs)
        self.assertIn("fewer than three such prompts", docs)


if __name__ == "__main__":
    unittest.main()
