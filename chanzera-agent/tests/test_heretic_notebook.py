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
        self.assertIn('REFUSAL_TARGET_DATASET = "mlabonne/harmful_behaviors"', source)
        self.assertIn('GOOD_PROMPT_DATASET = "mlabonne/harmless_alpaca"', source)
        self.assertIn("REFUSAL_REDUCTION_DATA_READY", source)
        self.assertIn("BAD_PROMPT_COUNT = 120", source)
        self.assertIn("REFUSAL_EVAL_COUNT = 100", source)
        self.assertIn('dataset = {json.dumps(REFUSAL_TARGET_DATASET)}', source)
        self.assertIn('split = "train[:{BAD_PROMPT_COUNT}]"', source)
        self.assertIn('dataset = {json.dumps(GOOD_PROMPT_DATASET)}', source)
        self.assertIn('optimization = "minimize"', source)
        self.assertIn("hf_username", source)
        self.assertNotIn("FALSE_POSITIVE_PROMPTS_PATH", source)
        self.assertNotIn("MIN_FALSE_POSITIVES", source)

    def test_docs_explain_adapter_deployment_and_local_hardware_boundary(self):
        docs = (ROOT / "docs" / "heretic-integration.md").read_text(encoding="utf-8")
        self.assertIn("not a standalone model", docs)
        self.assertIn("Intel HD 520", docs)
        self.assertIn("Multi-Brain Router", docs)
        self.assertIn("Shared Primary Brain", docs)
        self.assertIn("chanzera-shared", docs)
        self.assertIn("directly optimizes the refusal-classifier score", docs)
        self.assertIn("No additional Chanzera refusal policy", docs)


if __name__ == "__main__":
    unittest.main()
