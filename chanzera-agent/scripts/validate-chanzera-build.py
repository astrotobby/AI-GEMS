import json
import shutil
import subprocess
from pathlib import Path

root = Path(__file__).resolve().parents[1]
html = (root / "web" / "index.html").read_text(encoding="utf-8")
app_js = root / "web" / "app.js"
js_text = app_js.read_text(encoding="utf-8")
css = (root / "web" / "styles.css").read_text(encoding="utf-8")
node = shutil.which("node")
if not node:
    raise SystemExit("Node.js was not found.")
result = subprocess.run([node, "--check", str(app_js)], text=True, capture_output=True)
if result.returncode:
    print(result.stdout)
    print(result.stderr)
    raise SystemExit(result.returncode)
print("APP_JS_SYNTAX_OK")

required_html = [
    "<title>Chanzera.ai</title>",
    'id="sidebar"',
    'id="chatPanel"',
    'data-panel="browser"',
    'data-panel="code"',
    'data-panel="connectors"',
    'id="codePanel"',
    'id="connectorsPanel"',
    'id="connectorGrid"',
    'id="refreshConnectors"',
    'id="addCustomConnector"',
    'id="reasoningEffort"',
    'id="hfProviderStatus"',
    'id="refreshModelCatalog"',
    'id="libraryPanel"',
    'id="scheduledPanel"',
    'id="customizePanel"',
    'id="imagesPanel"',
    'id="notebookPanel"',
    'id="openCodeWorkspace"',
    'data-panel="heretic"',
    'id="hereticPanel"',
    'id="primaryBrainSelect"',
    'id="setPrimaryBrainBtn"',
    'id="useSharedBrainInCoding"',
    'id="hereticLaunch"',
    "heretic-cloud-runner.ipynb",
    'id="runCodeTask"',
    'id="stopCodeAgent"',
    'id="refreshCodeOutput"',
    'id="historyList"',
    'id="scheduleAdd"',
    '/chanzera-logo.png',
]
for value in required_html:
    if value not in html:
        raise SystemExit("Missing UI feature: " + value)
print("BRANDING_AND_AGENT_WORKSPACE_FEATURES_OK")

required_js = [
    'fetch("/tools/connectors"',
    'data-connector-action',
    'async function connectorAction',
    'loadConnectors()',
    'Hugging Face Inference Providers (hosted)',
    'reasoning_effort',
    'loadRoutes(refresh = false)',
    'heretic:"Heretic Model Lab"',
    'let MODEL = "chanzera-primary";',
    'fetch("/models/primary"',
    'use_shared_brain:!!byId("useSharedBrainInCoding")?.checked',
]
for value in required_js:
    if value not in js_text:
        raise SystemExit("Missing application behavior: " + value)
print("CONNECTOR_AND_MODEL_ROUTING_UI_OK")

required_css = [
    ".connector-grid",
    ".connector-card",
    ".connector-state",
    ".custom-connector-fields",
    ".reasoning-picker",
]
for value in required_css:
    if value not in css:
        raise SystemExit("Missing application styling: " + value)
print("CONNECTOR_AND_MODEL_STYLES_OK")

notebook_path = root / "notebooks" / "heretic-cloud-runner.ipynb"
notebook = json.loads(notebook_path.read_text(encoding="utf-8"))
if notebook.get("nbformat") != 4 or len(notebook.get("cells", [])) < 7:
    raise SystemExit("Heretic cloud runner notebook is missing or invalid.")
for index, cell in enumerate(notebook["cells"]):
    if cell.get("cell_type") == "code":
        compile("".join(cell.get("source", [])), f"heretic-cell-{index}", "exec")
heretic_docs = (root / "docs" / "heretic-integration.md").read_text(encoding="utf-8")
if "Multi-Brain Router" not in heretic_docs or "not a standalone model" not in heretic_docs:
    raise SystemExit("Heretic integration documentation is incomplete.")
print("HERETIC_NOTEBOOK_AND_INTEGRATION_OK")

for obsolete in ('id="chatTab"', 'id="browserTab"', 'id="codeTab"', 'byId("routeSelect")'):
    if obsolete in html or obsolete in js_text:
        raise SystemExit("Obsolete UI reference remains: " + obsolete)
print("OBSOLETE_UI_REFERENCES_ABSENT")
