"""
Verification script for BodhiRAG deployment and hardening checks.
Run: py -3.12 verify_fixes.py
"""
import os
import ast
import re


def r(p):
    return open(p, encoding="utf-8").read()


readme = r("README.md")
req = r("requirements.txt")
init = r("src/data_ingestion/__init__.py")
vc = r("src/graph_rag/vector_connector.py")
app_new = r("app_new.py")
gc = r("src/graph_rag/graph_connector.py")
ke = r("src/data_ingestion/knowledge_extractor.py")
cfg = r("src/core/config.py")
llm = r("src/services/llm_inference.py")

print("=== SYNTAX CHECKS ===")
py_files = [
    "app_new.py",
    "src/__init__.py",
    "src/data_ingestion/__init__.py",
    "src/data_ingestion/knowledge_extractor.py",
    "src/graph_rag/vector_connector.py",
    "src/graph_rag/graph_connector.py",
    "src/core/config.py",
    "src/core/security.py",
    "src/services/llm_inference.py",
]
all_syntax_ok = True
for f in py_files:
    if not os.path.exists(f):
        print("  MISSING  " + f)
        all_syntax_ok = False
        continue
    try:
        ast.parse(open(f, encoding="utf-8").read())
        print("  OK       " + f)
    except SyntaxError as e:
        print("  SYNTAX!  " + f + "  ->  " + str(e))
        all_syntax_ok = False

print()
print("=== FIX STATUS ===")

results = []


def check(label, cond):
    results.append((label, cond))
    print("  " + ("DONE  " if cond else "NEEDS ") + label)


check("FIX-01  README sdk_version=4.44.1", "sdk_version: 4.44.1" in readme)
check("FIX-02  README app_file=app_new.py", "app_file: app_new.py" in readme)
check("FIX-03  chromadb>=0.5.3 in req", "chromadb>=0.5.3" in req)
check("FIX-04  huggingface-hub>=0.26.0 in req", "huggingface-hub>=0.26.0" in req)
check("FIX-05  ImportError guard in __init__", "ImportError" in init)
check("FIX-06  gradio upper bound <5", "gradio>=4.44.1,<5.0.0" in req)
check("FIX-07  /tmp/chroma_db default in vc", "/tmp/chroma_db" in vc)

vc_tree = ast.parse(vc)
makedirs_in_init = False
for node in ast.walk(vc_tree):
    if isinstance(node, ast.FunctionDef) and node.name == "__init__":
        for child in ast.walk(node):
            if isinstance(child, ast.Attribute) and child.attr == "makedirs":
                makedirs_in_init = True
check("FIX-07  makedirs NOT in VectorStore.__init__", not makedirs_in_init)
check("FIX-07  cold-start copy lock in vc", "_COPY_LOCK" in vc and ".ready" in vc)
check("FIX-08  driver guard in graph_connector", "Neo4j unavailable" in gc)
check("FIX-09  triple.model_dump() used", "triple.model_dump()" in ke)
check("FIX-10  src/__init__.py exists", os.path.exists("src/__init__.py"))
check("FIX-11  structured messages in llm_inference", "build_rag_messages" in llm)
check("FIX-12  pytorch cpu wheel index", "download.pytorch.org/whl/cpu" in req)

pw_match = re.search(r'neo4j_password:\s*str\s*=\s*(["\'])([^"\']*)\1', cfg)
pw_is_empty = pw_match is not None and pw_match.group(2) == ""
check("FIX-13  config empty default password", pw_is_empty)
check("FIX-14  app_new uses Single-Page Workbench", "gr.Tabs" not in app_new)

print()
failed = [label for label, ok in results if not ok]
if all_syntax_ok and not failed:
    print("ALL CHECKS PASSED - ready to deploy")
else:
    if not all_syntax_ok:
        print("SYNTAX ERRORS found - fix before deploying")
    for label in failed:
        print("STILL NEEDS: " + label)
    raise SystemExit(1)
